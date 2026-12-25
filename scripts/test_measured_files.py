#!/usr/bin/env python3
"""measured_files.py and its readers on made-up Hub caches: a moved refs/main, a snapshot by commit only, a broken link, a
disk that is not mounted, the store the Hub library 2.x shares between repos, a download that was cut short, a file
replaced under the same name. No network, no phone, no model."""
import collections
import contextlib
import hashlib
import io
import itertools
import json
import os
import re
import shutil
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "android" / "bench")]
import measured_files as mf  # noqa: E402

REPO, NAME = "org/model", "model.litertlm"
OLD, NEW = b"the bytes we measure", b"the bytes that replaced them"
R1, R2, R3 = "1" * 40, "2" * 40, "3" * 40


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Cache(unittest.TestCase):
    """A Hub cache in a temp folder, and a record beside it."""

    def enterContext(self, manager):
        value = manager.__enter__()
        self.addCleanup(manager.__exit__, None, None, None)
        return value

    def setUp(self):
        self.top = Path(os.path.realpath(self.enterContext(tempfile.TemporaryDirectory(prefix="measured-files-"))))
        self.hub = self.top / "hub"
        self.record = self.top / "measured-files.json"
        self.clock = 1_700_000_000
        self.enterContext(mock.patch.dict(os.environ, {"HF_HUB_CACHE": str(self.hub)}))
        for name in ("BENCH_NO_SEND_WINDOW", "BENCH_SEND_BY", "HF_HUB_OFFLINE", "BENCH_EXTRA_CATALOG", "BENCH_MODELS_DIR"):
            os.environ.pop(name, None)
        self.enterContext(mock.patch.object(mf, "RECORD", str(self.record)))
        self.tracked, self.recipes = self.top / "tracked-models.json", self.top / "ortgenai-recipes.json"
        self.enterContext(mock.patch.object(mf, "TRACKED", str(self.tracked)))
        self.enterContext(mock.patch.object(mf, "RECIPES", str(self.recipes)))

    def repo(self, repo=REPO):
        return self.hub / ("models--" + repo.replace("/", "--"))

    def put(self, revision, data, name=NAME, repo=REPO, blob=None, main=False):
        """One file as the Hub library leaves it: a blob, and the snapshot's link to it, each made later than the last."""
        blob = blob or self.repo(repo) / "blobs" / sha(data)
        blob.parent.mkdir(parents=True, exist_ok=True)
        if not os.path.lexists(blob):
            blob.write_bytes(data)
        return self.link(revision, blob, name, repo, main)

    def link(self, revision, blob, name=NAME, repo=REPO, main=False):
        entry = self.repo(repo) / "snapshots" / revision / name
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.symlink_to(os.path.relpath(blob, entry.parent))
        self.clock += 60
        os.utime(entry, (self.clock, self.clock), follow_symlinks=False)
        if main:
            self.main(revision, repo)
        return entry

    def main(self, revision, repo=REPO):
        ref = self.repo(repo) / "refs" / "main"
        ref.parent.mkdir(parents=True, exist_ok=True)
        ref.write_text(revision)

    def measure(self, data, name=NAME, repo=REPO, revision=R1, since="2026-12-01", **more):
        """An entry in the record."""
        files = json.loads(self.record.read_text())["files"] if self.record.exists() else []
        files.append({"repo": repo, "file": name, "sha256": sha(data), "bytes": len(data), "since": since,
                      "revision": revision, **more})
        self.clock += 60
        self.record.write_text(json.dumps({"files": files}))
        os.utime(self.record, (self.clock, self.clock))


class Lookup(Cache):
    def test_unfinished_blob_is_never_a_hit(self):
        self.measure(OLD)
        self.put(R1, OLD, blob=self.repo() / "blobs" / (sha(OLD) + ".incomplete"))
        self.assertIsNone(mf.find(REPO, NAME).path)

    def test_a_moved_refs_main_hides_nothing(self):
        entry = self.put(R1, OLD, main=True)
        self.put(R2, b"another file", name="other.litertlm", main=True)
        self.measure(OLD)
        found = mf.find(REPO, NAME)
        self.assertEqual((found.state, found.path, found.sha256, found.why), (mf.HERE, str(entry), sha(OLD), ""))

    def test_a_snapshot_by_commit_only(self):
        entry = self.put(R1, OLD)
        self.measure(OLD)
        self.assertFalse((self.repo() / "refs").exists())
        self.assertEqual(mf.find(REPO, NAME).path, str(entry))

    def test_the_record_keeps_the_old_content_when_the_hub_replaced_it(self):
        old = self.put(R1, OLD)
        self.put(R2, NEW, main=True)
        self.measure(OLD)
        found = mf.find(REPO, NAME)
        self.assertEqual((found.state, found.path, found.sha256), (mf.HERE, str(old), sha(OLD)))

    def test_another_version_is_not_the_measured_one(self):
        self.put(R2, NEW, main=True)
        self.measure(OLD)
        found = mf.find(REPO, NAME)
        self.assertEqual((found.state, found.path), (mf.OTHER, None))
        self.assertIn(sha(NEW)[:8], found.why)
        self.assertIn(sha(OLD)[:8], found.why)

    def test_no_record_refs_main_decides_and_nothing_else(self):
        """Two versions in the cache: the older one's folder is listed first or last, its entry is made first or last, its
        bytes are older or newer by the file's time. The answer is the version refs/main names, or a row's commit."""
        for case, (old_commit, new_commit, old_last, old_bytes_newer) in enumerate(
                itertools.product((R1, R3), (R2,), (False, True), (False, True))):
            repo = f"org/case{case}"
            order = [(new_commit, NEW), (old_commit, OLD)] if old_last else [(old_commit, OLD), (new_commit, NEW)]
            paths = {data: self.put(commit, data, repo=repo) for commit, data in order}
            for data, newer in ((OLD, old_bytes_newer), (NEW, not old_bytes_newer)):
                os.utime(paths[data], (self.clock + newer * 60,) * 2)
            for main, data in ((new_commit, NEW), (old_commit, OLD)):
                with self.subTest(repo=repo, old_listed_first=old_commit == R1, old_last=old_last,
                                  old_bytes_newer=old_bytes_newer, main=main[0]):
                    self.main(main, repo)
                    found = mf.find(repo, NAME)
                    self.assertEqual((found.state, found.path, found.sha256), (mf.HERE, str(paths[data]), sha(data)))
                    self.assertIn("2 versions of it are here and no record", found.why)
                    for commit, content in order:
                        self.assertEqual(mf.find(repo, NAME, commit).path, str(paths[content]))

    def test_no_record_no_other_version_stands_in(self):
        old = self.put(R1, OLD)
        entry = self.put(R2, NEW, main=True)
        entry.resolve().unlink()                                       # its bytes are gone
        found = mf.find(REPO, NAME)
        self.assertEqual((found.state, found.path, found.link), (mf.ABSENT, None, str(entry)))
        entry.unlink()
        self.link(R2, Path("/Volumes/no-such-disk") / "blobs" / sha(NEW))   # its bytes are on a disk that is away
        found = mf.find(REPO, NAME)
        self.assertEqual((found.state, found.path), (mf.AWAY, None))
        self.main(R3)                                                  # a commit whose folder lacks it
        found = mf.find(REPO, NAME)
        self.assertEqual((found.state, found.path), (mf.ABSENT, None))
        self.assertIn("no record says which content is measured", found.why)
        (self.repo() / "refs" / "main").unlink()                       # downloaded by commit
        self.assertEqual(mf.find(REPO, NAME).path, None)
        self.measure(OLD)
        self.assertEqual(mf.find(REPO, NAME).path, str(old))

    def test_a_row_that_names_a_revision_gets_that_one(self):
        old = self.put(R1, OLD)
        self.put(R2, NEW, main=True)
        self.measure(NEW, revision=R2)
        found = mf.find(REPO, NAME, R1)
        self.assertEqual((found.path, found.why), (str(old), ""))
        found = mf.find(REPO, NAME, R3)
        self.assertEqual(found.state, mf.ABSENT)
        self.assertIn("no list of ours says what this one has", found.why)

    def test_a_commit_that_left_the_file_as_it_is(self):
        """The repo moved from R1 to R2 and the file did not change: a row that names R1 has its file."""
        same = self.put(R2, OLD, main=True)
        self.tracked.write_text(json.dumps({"models": [{"files": {"litert-lm": {
            "repo": REPO, "file": NAME, "revision": R1, "sha256": sha(OLD), "bytes": len(OLD)}}}]}))
        self.assertEqual(mf.find(REPO, NAME, R1).path, str(same))
        self.put(R3, NEW, main=True)
        self.assertEqual(mf.find(REPO, NAME, R1).path, str(same))
        own = self.put(R1, OLD)
        self.put("4" * 40, OLD, main=True)
        self.assertEqual(mf.find(REPO, NAME, R1).path, str(own))
        self.tracked.unlink()
        self.measure(OLD, revision=R3, since="2026-11-01")   # an earlier entry of the record names a commit too
        self.measure(NEW, revision=R2)
        self.assertEqual(mf.content_at(REPO, NAME, R3)["sha256"], sha(OLD))

    def test_an_mlx_folder_by_its_content(self):
        import model_bits
        data = {"config.json": b"{}", "tokenizer.json": b"words", "model.safetensors": b"weights"}
        for name, body in data.items():
            self.put(R2, body, name=name)
        self.put(R3, b"{}", name="config.json", main=True)
        own = str(self.repo() / "snapshots" / R1)
        self.assertEqual(mf.find_folder(REPO, R1), own)
        for name, body in data.items():   # another folder with every name, listed first, with other weights
            self.put("0" * 40, body if name != "model.safetensors" else b"others", name=name)
        self.tracked.write_text(json.dumps([{"repo": REPO, "file": "", "revision": R1, "bytes": 1,   # as the lists write it
                                             "sha256": model_bits.content_key({n: sha(b) for n, b in data.items()})}]))
        self.put(R1, b"{}", name="config.json")   # a partial snapshot must not hide a complete one
        self.assertEqual(mf.find_folder(REPO, R1), str(self.repo() / "snapshots" / R2))
        import mlxlm_mac
        self.assertEqual(str(mlxlm_mac.model_folder(REPO, None, R1)[0]), str(self.repo() / "snapshots" / R2))
        (self.repo() / "blobs" / sha(b"weights")).unlink()
        self.assertEqual(mf.find_folder(REPO, R1), own)

    def test_the_npu_file_by_its_content(self):
        import litertlm_npu_mac as npu
        with mock.patch.object(npu, "SHA256", sha(OLD)):
            pinned = self.repo(npu.MODEL) / "snapshots" / npu.REVISION / npu.FILE
            self.put(R3, NEW, name=npu.FILE, repo=npu.MODEL)
            self.assertEqual(npu.model_path(), pinned)
            later = self.put(R2, OLD, name=npu.FILE, repo=npu.MODEL)
            self.assertEqual(npu.model_path(), later)

    def test_the_content_the_caller_names(self):
        self.put(R1, OLD)
        entry = self.put(R2, NEW)
        self.measure(OLD)
        self.assertEqual(mf.find(REPO, NAME, sha256=sha(NEW), size=len(NEW)).path, str(entry))
        self.assertEqual(mf.find(REPO, NAME, sha256=sha(b"x"), size=1).state, mf.OTHER)

    def test_a_link_to_a_file_that_is_gone(self):
        entry = self.put(R1, OLD, main=True)
        entry.resolve().unlink()
        for _ in range(2):
            found = mf.find(REPO, NAME)
            self.assertEqual((found.state, found.path, found.link), (mf.ABSENT, None, str(entry)))
            self.assertIn("a link to a file that is gone", found.why)
            self.measure(OLD)

    def test_a_disk_that_is_not_mounted(self):
        volumes = self.top / "Volumes"
        far = volumes / "Disk" / "blobs" / sha(OLD)
        far.parent.mkdir(parents=True)
        far.write_bytes(OLD)
        blob = self.repo() / "blobs" / sha(OLD)
        blob.parent.mkdir(parents=True)
        blob.symlink_to(far)
        self.link(R1, blob, main=True)
        mounted = {str(volumes / "Disk")}
        with mock.patch.object(mf, "VOLUMES", str(volumes)), mock.patch.object(mf, "is_mounted", mounted.__contains__):
            for _ in range(2):
                self.assertEqual(mf.find(REPO, NAME).state, mf.HERE)
                self.measure(OLD)
            far.unlink()   # the empty folder an unmounted disk can leave behind is no disk
            self.assertEqual(mf.find(REPO, NAME).state, mf.ABSENT)
            mounted.clear()
            found = mf.find(REPO, NAME)
            self.assertEqual((found.state, found.path), (mf.AWAY, None))
            self.assertIn("Disk, a disk that is not mounted", found.why)
            self.record.unlink()
            self.assertEqual(mf.find(REPO, NAME).state, mf.AWAY)
            shutil.rmtree(self.repo())   # the whole folder of the repo is a link to that disk
            self.repo().symlink_to(volumes / "Disk" / "models--org--model")
            for _ in range(2):
                found = mf.find(REPO, NAME)
                self.assertEqual((found.state, found.path), (mf.AWAY, None))
                self.assertIn("a disk that is not mounted", found.why)
                self.measure(OLD)

    def test_the_name_of_the_shared_store_is_no_sha256(self):
        other = sha(b"a hash of another kind")
        store = self.hub / "blobs" / other[:2] / other
        store.parent.mkdir(parents=True)
        store.write_bytes(OLD)
        blob = self.repo() / "blobs" / sha(OLD)
        blob.parent.mkdir(parents=True)
        blob.symlink_to(os.path.relpath(store, blob.parent))
        entry = self.link(R1, blob)
        self.assertEqual(mf.blob_sha256(entry), sha(OLD))
        straight = self.link(R2, store)   # the library 2.2.0 linked a snapshot straight to the store
        self.assertIsNone(mf.blob_sha256(straight))
        self.assertIsNone(mf.find(REPO, NAME).sha256)
        self.measure(OLD)
        self.assertEqual(mf.find(REPO, NAME).path, str(entry))

    def test_a_copy_whose_name_tells_no_sha256_is_read_when_small(self):
        blob = self.repo() / "blobs" / hashlib.sha1(OLD).hexdigest()
        entry = self.put(R1, OLD, blob=blob)
        self.measure(OLD)
        self.assertEqual(mf.find(REPO, NAME)[:3], (mf.HERE, str(entry), sha(OLD)))
        with mock.patch.object(mf, "SMALL", 0):
            found = mf.find(REPO, NAME)
            self.assertEqual(found[:3], (mf.UNREAD, str(entry), None))
            self.assertEqual(mf.check_sha256(found), sha(OLD))
            blob.write_bytes(bytes(reversed(OLD)))   # the same size, other bytes
            with self.assertRaisesRegex(ValueError, "measured is"):
                mf.check_sha256(mf.find(REPO, NAME))
        self.assertEqual(mf.find(REPO, NAME).state, mf.OTHER)

    def test_a_download_that_was_cut_short(self):
        entry = self.put(R1, OLD)
        entry.resolve().write_bytes(OLD[:7])
        self.measure(OLD)
        found = mf.find(REPO, NAME)
        self.assertEqual((found.state, found.path), (mf.CUT, None))
        self.assertIn(f"7 of {len(OLD)} bytes", found.why)

    def test_a_blob_no_snapshot_lists(self):
        entry = self.put(R1, OLD)
        blob = entry.resolve()
        entry.unlink()
        self.assertEqual(mf.find(REPO, NAME).state, mf.ABSENT)
        self.measure(OLD)
        self.assertEqual(mf.find(REPO, NAME).path, str(blob))

    def test_the_entry_with_the_latest_date_counts(self):
        self.measure(NEW, since="2026-12-20")
        self.measure(OLD, since="2026-11-02")
        self.assertEqual(mf.recorded(REPO, NAME)["sha256"], sha(NEW))
        self.measure(OLD, since="2026-12-22")   # the file changed on disk: it is read again
        self.assertEqual(mf.recorded(REPO, NAME)["sha256"], sha(OLD))

    def test_nothing_at_all(self):
        self.assertEqual(mf.find(REPO, NAME)[:2], (mf.ABSENT, None))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(mf.main(["find", REPO, NAME]), 1)
            self.put(R1, OLD, main=True)
            self.assertEqual(mf.main(["find", REPO, NAME]), 0)
        self.assertIn("no record names this file", out.getvalue())


class Sections(unittest.TestCase):
    """One model written twice: other headers, the same sections."""
    MEASURED = "868a11d5cf85629305a8e310e5acbd1bf8024d7a8c963770e97cfbf442cca246"
    AGAIN = "89b441f8526cae115a3df25929ccb29bd290229160554e116ff5347411adc7f0"

    def test_the_header_is_not_compared_and_every_section_is(self):
        import model_bits
        found = [{"begin": 8, "end": 13, "kind": 2, "items": {"model_type": "tf_lite_embedder"}},
                 {"begin": 16, "end": 19, "kind": 5, "items": {}}]
        with tempfile.TemporaryDirectory() as top, mock.patch.object(model_bits, "litertlm_sections", lambda src: found):
            read = []
            for name, data in (("a", b"09:00 idEMBED---TOK"), ("b", b"10:00 xyEMBED---TOK"), ("c", b"09:00 idEMBED---TOX")):
                path = Path(top, name)
                path.write_bytes(data)
                read.append(mf.sections(path))
        self.assertEqual(read[0], [("tf_lite_embedder", 5, sha(b"EMBED")), ("kind 5", 3, sha(b"TOK"))])
        self.assertEqual(read[0], read[1])
        self.assertNotEqual(read[0], read[2])

    def test_both_files_are_one_model_to_the_readers_of_records(self):
        import check_against
        import cloud_week_import
        import count_moves
        self.assertEqual([mf.model_sha256(s) for s in (self.AGAIN, self.MEASURED, "f" * 64, None)],
                         [self.MEASURED, self.MEASURED, "f" * 64, None])
        rec = {s: {"model": {"sha256": s}, "conditions": {}} for s in (self.AGAIN, self.MEASURED, "f" * 64)}
        a, b, c = (cloud_week_import.file_of(rec[s]) for s in rec)
        self.assertTrue(a == b != c)
        records = types.SimpleNamespace(of=lambda row: rec[row["model_sha256"]])
        a, b, c = (count_moves.alike([{"model_sha256": s}], records) for s in rec)
        self.assertTrue(a == b != c)
        a, b, c = (types.SimpleNamespace(file_sha256=s, family="litert-lm", file="m.litertlm") for s in rec)
        self.assertEqual([check_against._file_status(a, x) for x in (b, c)], [check_against.SAME, check_against.DIFFERS])


class OneModelInTheTables(unittest.TestCase):
    """A check run on the file written again never takes the place of the full sitting on the measured one."""

    def test_the_tables_the_history_and_the_session_check(self):
        import regression_watch
        import render_leaderboard as board
        row = {s: {"model_sha256": s, "engine_version": "v1", "model_file": "m", "device": "d"} for s in (Sections.AGAIN, Sections.MEASURED, "f" * 64)}
        a, b, c = row.values()
        self.assertEqual([board._same_engine_and_file([a], [x]) for x in (b, c)], [True, False])
        self.assertEqual([board.bits_apart(a, x) for x in (b, c)], [[], None])
        with tempfile.TemporaryDirectory() as top:
            for name, sha256 in zip("abc", row):
                Path(top, name).write_text(json.dumps({"model": {"sha256": sha256, "file": "m"}}))
            a, b, c = (regression_watch.point_files(top, {"sources": [name]}) for name in "abc")
        self.assertIsNone(regression_watch.file_change(b, a))
        self.assertIsNotNone(regression_watch.file_change(b, c))


def message(*fields):
    """A protobuf message of (number, bytes) and (number, int) below 128."""
    return b"".join(bytes([number << 3 | (2 if isinstance(value, bytes) else 0)]) + (bytes([len(value)]) + value if isinstance(value, bytes) else bytes([value]))
                    for number, value in fields)


class Parts(unittest.TestCase):
    """Two model files are one for a task where every part that can change what it measures is the same."""
    FIXED, TEXT = "native-benchmark-1024x256", "long-context-1024-gen256"

    def marks(self, header=b"09:00 id", graph=b"GRAPH", weights=(b"W1", b"W2"), tokenizer=b"TOK", length=9, template=b"{{ messages }}", items=()):
        import model_bits
        metadata = message((5, length), (7, template), (2, b"stop"))
        found, data = [], header
        for kind, part, more in ((3, graph + b"".join(weights), {"model_type": "tf_lite_prefill_decode", **dict(items)}), (6, tokenizer, {}), (5, metadata, {})):
            found.append({"begin": len(data), "end": len(data) + len(part), "kind": kind, "items": more})
            data += part + b"--"
        places = [(data.index(w), len(w)) for w in weights]
        with tempfile.TemporaryDirectory() as top, mock.patch.object(model_bits, "litertlm_sections", lambda src: found), \
                mock.patch.object(model_bits, "weight_places", lambda src, sections: places):
            path = Path(top, "m.litertlm")
            path.write_bytes(data)
            read = mf.read_parts(path)
        self.assertEqual((read["sha256"], read["bytes"], len(read["sections"])), (sha(data), len(data), 3))
        return read["parts"]

    def point(self, name, task, platform="mac", tokens=(("1024", "256"),)):
        return {"sha256": name, "task": task, "platform": platform, "tokens": list(tokens)}

    def test_the_parts_and_what_they_can_change(self):
        base, tokens = self.marks(), "tokenizer"
        for change, fixed, text, rest in (
                ({"header": b"10:00 xy"}, "", "", ""), ({"template": b"{{ other }}"}, "", "chat template", "chat template"),
                ({"length": 8}, "generation defaults", "generation defaults", ""), ({"tokenizer": b"TIK"}, tokens, tokens, ""),
                ({"graph": b"GRAPE"}, "graph (the same weights)", "graph (the same weights)", ""),
                ({"weights": (b"W1", b"W3")}, "weights and graph", "weights and graph", ""),
                ({"items": (("sha256", "ab"),)}, "", "", ""), ({"items": (("backend_constraint", "cpu"),)}, "graph (the same weights)", "graph (the same weights)", "")):
            with self.subTest(**change), mock.patch.object(mf, "file_parts", lambda: {"a": base, "b": self.marks(**change)}):
                self.assertEqual([mf.what_differs("a", "b", *x) for x in ((self.FIXED, "mac"), (self.FIXED, "linux"), (self.TEXT, "mac"))], [(fixed, rest), (text, ""), (text, "")])
                self.assertIsNone(mf.what_differs("a", "c", self.FIXED, "mac"))      # nobody has read the parts of c
                for task, differs in ((self.FIXED, fixed), (self.TEXT, text)):
                    said = mf.compared(self.point("a", task), self.point("b", task))
                    self.assertEqual(said, (not differs, f"{mf.OTHER_FILE}; what differs: {differs}" if differs else "",
                                            f"{mf.OTHER_FILE}; only the {rest} differs; both runs read 1,024 tokens and wrote 256" if rest and not differs else ""))
                    self.assertEqual(mf.compared(self.point("a", task), self.point("c", task)), (False, f"{mf.OTHER_FILE}; what differs is not known", ""))
                    self.assertEqual(mf.compared(self.point("c", task), self.point("c", task)), (True, "", ""))

    def test_a_mixture_is_not_one_file(self):
        for point in ({"sha256": "a / b"}, {"sha256": "", "commit": "repo/a@1 / repo/a@2"}):
            self.assertEqual(mf.compared(point, point), (None, mf.UNKNOWN_FILE, ""))

    def test_a_part_that_cannot_change_the_counts_needs_the_counts(self):
        with mock.patch.object(mf, "file_parts", lambda: {"a": self.marks(), "b": self.marks(template=b"{{ other }}")}):
            for tokens, words in (([("1024", "256")], ""), ([("1024", "255")], "the two did not read and write the same number"), ([("1024", "256"), ("1024", "250")], "a record does not hold"),
                                  ([("", "256")], "a record does not hold"), ([], "a record does not hold"), (None, "a record does not hold")):
                two = [self.point("a", self.FIXED), self.point("b", self.FIXED, tokens=tokens or [])]
                if tokens is None:
                    del two[1]["tokens"]
                for old, new in (two, two[::-1]):
                    one, why, note = mf.compared(old, new)
                    self.assertEqual((one, bool(note)), (not words, not words), (tokens, why))
                    self.assertIn(words, why)

    def test_which_parts_the_task_reads(self):
        self.assertEqual([mf.parts_that_count(*x) for x in (("native-benchmark-20x128", "android"), ("native-benchmark-20x128", "ios"), ("native-benchmark-20x128", "linux"), ("short-chat", "mac"))],
                         [mf.PARTS[:3], mf.PARTS[:3], mf.PARTS, mf.PARTS])

    def test_the_table_of_the_files_that_were_replaced(self):
        with open(ROOT / "models" / "file-parts.json", encoding="utf-8") as fh:
            files = json.load(fh)["files"]
        self.assertEqual(len({e["sha256"] for e in files}), len(files))
        for e in files:
            self.assertTrue(mf.is_sha256(e["sha256"]) and re.fullmatch(r"[0-9a-f]{40}", e["commit"]), e["file"])
            self.assertEqual(set(e["parts"]), {*mf.PARTS, "large weights"})
            self.assertTrue(e["sections"] and sum(size for _, size, _ in e["sections"]) < e["bytes"] and all(mf.is_sha256(s) for *_, s in e["sections"]), e["file"])
        for a, b in itertools.combinations(files, 2):       # the marks say what the sections say
            graphs = [sorted(s for s in e["sections"] if s[0].startswith("tf_lite")) for e in (a, b)]
            if a["parts"]["weights and graph"] == b["parts"]["weights and graph"]:
                self.assertEqual(*graphs)
                self.assertEqual(a["parts"]["large weights"], b["parts"]["large weights"])


class OfRecord(unittest.TestCase):
    """Which model file a stored record read."""

    def test_what_says_so_and_whether_two_are_one(self):
        self.assertEqual([mf.known_by(why) for why in ("", "the record", "session_provenance.txt", "the commit the record names", "NOTES.md and its size",
                                                       "the only content of its name with this size", "the only content its name ever had")],
                         ["", "", "", "commit", "size", "size", "name"])
        self.assertEqual([mf.commit_of({"model": m, "modelRevision": r}) for m, r in (({"id": "o/m/int4", "file": NAME}, R1), ({"hfRepoId": "o/m"}, R1.upper()),
                                                                                      ({"id": "o/m"}, "main"), ({}, R1), ("o/m", R1))],
                         [f"o/m/{NAME}@{R1}", f"o/m/@{R1}", "", "", ""])
        a, b, none, first, second = ({"sha256": s, "task": "short-chat", "commit": c} for s, c in (("a", "1"), ("b", "1"), ("", ""), ("", "1"), ("", "2")))
        self.assertEqual([mf.compared(*two)[0] for two in ((a, a), (a, b), (a, none), (none, none), (first, first), (first, second), (a, first))],
                         [True, False, None, None, True, None, True])
        named, other, hashed = ({**none, "model_id": "o/m", "file": f} for f in (NAME, "another.litertlm", NAME))
        self.assertEqual([mf.compared(*two)[0] for two in ((named, named), (named, other), (named, dict(hashed, sha256="a")), (dict(named, commit="1"), dict(named, commit="2")))],
                         [True, None, True, None], "a name is enough where a side has neither a hash nor a commit")

    def test_the_job_of_a_rented_iphone_names_the_file(self):
        job = {"conditions": {"ddp": {"modelSha256": "c" * 64}}}
        self.assertEqual(self.ask(**job), ("c" * 64, "the record"))
        self.assertEqual(self.ask(model={"sha256": "d" * 64}, **job), ("d" * 64, "the record"))
        for other in ({"conditions": None}, {"conditions": {"ddp": None}}, {"conditions": {"ddp": {}}}):
            self.assertEqual(self.ask(day="2026-07-01", **other), ("", ""))

    def ask(self, model=None, path=None, day="2026-05-01", names=(), sessions=(), commits=(), **record):
        known = {"commits": dict(commits), "sessions": dict(sessions), "names": dict(names), "read": "2026-06-01T12:00"}
        model = {"id": "org/model/int4", "file": NAME, **(model or {})}
        with mock.patch.object(mf, "old_files", lambda: known):
            return mf.of_record({"model": model, "timestamp": f"{day}T00:00:00Z", **record}, path)

    def test_the_record_then_the_commit_then_the_name(self):
        one, two, same = ({"sha256": n * 64, "bytes": size, "since": day} for n, size, day in (("1", 10, "2026-01-01"), ("2", 20, "2026-02-01"), ("3", 20, "2026-03-01")))
        names, commit = {("org/model", NAME): [one]}, {("org/model", NAME, R1): "c" * 64}
        self.assertEqual(self.ask({"sha256": "f" * 64}, names=names, commits=commit, modelRevision=R1), ("f" * 64, "the record"))
        self.assertEqual(self.ask(names=names, commits=commit, modelRevision=R1), ("c" * 64, "the commit the record names"))
        self.assertEqual(self.ask(names=names, modelRevision=R2), ("", ""))       # it names a commit that no list has: its name is not asked
        self.assertEqual(self.ask(names=names, modelRevision="main")[0], "")     # nor where it names a branch
        for at, want in (("2026-06-01T11:59:00Z", "1"), ("2026-06-01T12:00:00Z", ""), ("2026-06-01T20:59:00.5+09:00", "1"), ("2026-06-01T21:00:00+09:00", ""), ("", ""), ("May", "")):
            self.assertEqual(self.ask(names=names, timestamp=at)[0][:1], want, at)
        for contents, size, day, want in (([one, two], None, "2026-01-31", "1"), ([one, two], 20, "2026-01-31", ""), ([one, two], None, "2026-02-01", ""),
                                          ([one], None, "2025-12-31", ""), ([one], None, "2026-05-01", "1"), ([one, two], None, "2026-05-01", ""), ([one, two], 20, "2026-05-01", "2"),
                                          ([one, two, same], 20, "2026-05-01", ""), ([one, two], 30, "2026-05-01", ""), ([one], 30, "2026-05-01", ""),
                                          ([one], None, "2026-06-02", ""), ([], None, "2026-05-01", "")):
            with self.subTest(contents=len(contents), size=size, day=day):
                sha256, why = self.ask({"onDiskSizeBytes": size} if size else {}, day=day, names={("org/model", NAME): contents})
                self.assertEqual((sha256[:1], bool(why)), (want, bool(want)))

    def test_its_session(self):
        with tempfile.TemporaryDirectory() as top:
            folder = Path(top, "2026-05-01-week", "device-jsonl")
            folder.mkdir(parents=True)
            path = str(folder / "r1.json")
            said = {("2026-05-01-week", NAME): {"sha256": "5" * 64, "said_in": "NOTES.md", "by": "hash"}}
            self.assertEqual(self.ask(path=path, sessions=said), ("5" * 64, "NOTES.md"))
            self.assertEqual(self.ask(path=path, sessions={k: {**v, "by": "size"} for k, v in said.items()}), ("5" * 64, "NOTES.md and its size"))
            self.assertEqual(self.ask(path=path, model={"file": "other"}, sessions=said), ("", ""))
            notes = folder.parent / "session_provenance.txt"
            notes.write_text("core-ai bundle org/model/int4: macOS main.hash=" + "7" * 64 + "\n" + "".join(
                f"litert-local bundle litert-local/m-{name}: ~/m sha256={digit * 64} bytes=1\n" for name, digit in (("a", "1"), ("a-rope", "2"), ("b", "3"), ("b", "4"))))
            for name, digit in (("a", "1"), ("a-rope", "2"), ("b", ""), ("c", "")):       # b has two
                self.assertEqual(self.ask(path=path, model={"id": f"litert-local/m-{name}"})[0], digit * 64)
            self.assertEqual(self.ask(path=path, runtime="core-ai")[0], "7" * 64)
            self.assertEqual(self.ask(path=path, runtime="core-ai", model={"id": "org/other"}), ("", ""))

    def test_a_row_of_the_summary_without_a_sha256(self):
        """It names its record, and the same look-up answers for that; a point of the regression watch has it."""
        import regression_watch
        source, asked = "results/raw/2026-05-01-week/device-jsonl/r1.json", []
        with tempfile.TemporaryDirectory() as top, mock.patch.object(mf, "ROOT", top), \
                mock.patch.object(mf, "old_files", lambda: {"commits": {("org/model", NAME, R1): "c" * 64}, "sessions": {}, "names": {}, "read": ""}):
            mf.of_source.cache_clear()
            self.addCleanup(mf.of_source.cache_clear)
            path = Path(top, source)
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"model": {"id": "org/model/int4", "file": NAME}, "modelRevision": R1}))
            self.assertEqual(mf.of_source(source), ("c" * 64, "the commit the record names"))
            Path(top, "broken.json").write_text("{")
            self.assertEqual([mf.of_source(s) for s in ("broken.json", "not-here.json", "")], [("", "")] * 3)
        with mock.patch.object(mf, "of_source", lambda s: asked.append(s) or ("c" * 64, "")), mock.patch.multiple(
                regression_watch, arm_row=lambda rows: collections.defaultdict(str), prompt_of=str, harness_of=str), \
                mock.patch.object(regression_watch.same_way, "way", lambda rows, a: {}):
            point = regression_watch.point_of([{"source": source}, {"source": "of its own", "model_sha256": "d" * 64}])
        self.assertEqual((point["sha256"], asked), (["c" * 64, "d" * 64], [source]))

    def test_the_list_of_the_repository(self):
        with open(ROOT / "models" / "files-of-old-records.json", encoding="utf-8") as fh:
            data = json.load(fh)
        for e in data["commits"]:
            self.assertTrue(mf.is_sha256(e["sha256"]) and re.fullmatch(r"[0-9a-f]{40}", e["revision"]) and e["by"] == "commit", e)
        for e in data["sessions"]:
            self.assertTrue(mf.is_sha256(e["sha256"]) and e["said_in"] and e["by"] in ("hash", "start of its hash", "size"), e)
        for e in data["names"]:
            self.assertEqual(e["by"], "size")
            shas = [c["sha256"] for c in e["contents"]]
            self.assertTrue(shas and len(set(shas)) == len(shas) and all(map(mf.is_sha256, shas)), e)
            self.assertTrue(all(isinstance(c["bytes"], int) and c["since"] < data["names_read"][:10] for c in e["contents"]), e)


class Runner(Cache):
    """android/bench/run_cell.py: what the evening plan, the start test and a launch ask."""

    def setUp(self):
        super().setUp()
        import run_cell
        self.rc = run_cell
        self.pushed, self.fetched = [], []
        self.enterContext(mock.patch.object(run_cell, "push_verified", lambda local, dev, serial, want_sha=None:
                                            self.pushed.append((os.path.realpath(local), want_sha))))
        self.on_hub = {}   # revision -> bytes; "main" is what the Hub has now

        def download(repo, name, revision="main", force_download=False, **kwargs):
            self.fetched.append((revision, force_download))
            data = self.on_hub[revision]
            commit = R2 if revision == "main" else revision
            blob = self.repo() / "blobs" / sha(data)
            if force_download:
                blob.write_bytes(data)
            entry = self.repo() / "snapshots" / commit / name
            return str(entry if os.path.lexists(entry) else self.put(commit, data, main=revision == "main"))

        def info(repo, revision=None, files_metadata=False):
            data = self.on_hub["main"]
            return types.SimpleNamespace(siblings=[types.SimpleNamespace(
                rfilename=NAME, size=len(data), lfs=types.SimpleNamespace(sha256=sha(data)))])
        self.enterContext(mock.patch.dict(sys.modules, {"huggingface_hub": types.SimpleNamespace(
            hf_hub_download=download, HfApi=lambda: types.SimpleNamespace(model_info=info),
            list_repo_files=lambda repo: [NAME])}))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def launch(self, revision=None):
        return self.rc.ensure_model(REPO, NAME, "litert-lm", "serial", revision)

    def test_a_replaced_file_does_not_change_what_is_measured(self):
        self.on_hub = {"main": NEW, R1: OLD}
        self.put(R1, OLD)
        self.measure(OLD)
        self.launch()
        self.assertEqual((self.pushed, self.fetched), ([(str(self.repo() / "blobs" / sha(OLD)), sha(OLD))], []))

    def test_a_measured_file_that_is_not_here_is_fetched_at_its_own_commit(self):
        self.on_hub = {"main": NEW, R1: OLD}
        self.put(R2, NEW, main=True)
        self.measure(OLD)
        self.launch()
        self.assertEqual((self.fetched, self.pushed[0][1]), ([(R1, False)], sha(OLD)))

    def test_a_cut_copy_is_fetched_whole(self):
        self.on_hub = {R1: OLD}
        self.put(R1, OLD).resolve().write_bytes(OLD[:5])
        self.measure(OLD)
        self.launch()
        self.assertEqual((self.fetched, self.pushed[0][1]), ([(R1, True)], sha(OLD)))

    def test_a_commit_with_other_bytes_is_not_measured(self):
        self.on_hub = {R1: NEW}
        self.measure(OLD)
        with self.assertRaisesRegex(SystemExit, "another version is here"):
            self.launch()
        self.assertEqual(self.pushed, [])

    def test_a_copy_that_must_be_read_is_checked(self):
        blob = self.repo() / "blobs" / hashlib.sha1(OLD).hexdigest()
        self.put(R1, bytes(reversed(OLD)), blob=blob)
        self.measure(OLD)
        with mock.patch.object(mf, "SMALL", 0), self.assertRaisesRegex(SystemExit, "measured is"):
            self.launch()
        self.assertEqual(self.pushed, [])

    def test_in_the_no_send_window_nothing_is_fetched(self):
        self.on_hub = {"main": NEW, R1: OLD}
        self.put(R2, NEW, main=True)
        self.measure(OLD)
        with mock.patch.object(self.rc, "no_send_window", return_value="02:00-07:00"), \
                self.assertRaisesRegex(SystemExit, "no-send window .*another version is here"):
            self.launch()
        self.assertEqual((self.pushed, self.fetched), ([], []))

    def test_a_file_no_record_names_is_the_hub_s_newest_but_is_not_fetched_twice(self):
        self.on_hub = {"main": NEW}
        self.put(R1, NEW)                       # the same content, under an older commit
        self.put(R3, b"else", name="other", main=True)
        with mock.patch.dict(os.environ, {self.rc.WAIT_TOOL: "/nonexistent"}), \
                mock.patch.object(self.rc, "report", lambda *a: None), \
                mock.patch.object(self.rc, "host_stage", lambda *a: contextlib.nullcontext()):
            self.launch()
            self.assertEqual((self.fetched, len(self.pushed)), ([], 1))
            self.on_hub["main"] = OLD
            self.launch()
        self.assertEqual((self.fetched, self.pushed[1][0]), ([("main", False)], str(self.repo() / "blobs" / sha(OLD))))

    def test_the_command_line_hands_the_row_s_commit_on(self):
        class Asked(Exception):
            pass

        for more in ([], ["--revision", R3]):
            with mock.patch.object(self.rc, "load_pins", lambda serial: {}), \
                    mock.patch.object(self.rc, "ensure_model", side_effect=Asked) as ensure, \
                    mock.patch.object(sys, "argv", ["run_cell.py", "--model-id", REPO, "--runtime", "litert-lm", "--backend",
                                                    "cpu", "--task", "short-chat", "--file", NAME, "--serial", "s",
                                                    "--out", str(self.top), *more]), \
                    self.assertRaises(Asked):
                self.rc.main()
            self.assertEqual(ensure.call_args.args, (REPO, NAME, "litert-lm", "s", R3 if more else None))

    def test_a_night_with_two_versions_and_no_record(self):
        new = self.put(R2, NEW, main=True)
        self.put(R3, OLD)                                              # an older version, fetched later by its commit
        copy, = self.rc.cell_copies(REPO, "litert-lm", NAME)
        self.assertEqual((copy.local, copy.sha), (str(new), sha(NEW)))
        with mock.patch.object(self.rc, "no_send_window", return_value="02:00-07:00"):
            self.launch()
            self.assertEqual(os.path.realpath(self.pushed[0][0]), str(new.resolve()))
            new.resolve().unlink()
            with self.assertRaisesRegex(SystemExit, "no-send window"):
                self.launch()
        self.assertEqual((len(self.pushed), self.fetched), (1, []))
        self.assertIsNone(self.rc.cell_copies(REPO, "litert-lm", NAME)[0].local)

    def test_a_copy_whose_hash_is_not_known_is_not_taken_for_the_hub_s(self):
        self.on_hub = {"main": NEW}
        self.put(R1, bytes(reversed(NEW)), blob=self.repo() / "blobs" / hashlib.sha1(OLD).hexdigest(), main=True)
        with mock.patch.dict(os.environ, {self.rc.WAIT_TOOL: "/nonexistent"}), mock.patch.object(mf, "SMALL", 0), \
                mock.patch.object(self.rc, "report", lambda *a: None), \
                mock.patch.object(self.rc, "host_stage", lambda *a: contextlib.nullcontext()):
            self.launch()
        self.assertEqual((self.fetched, self.pushed[0][0]), ([("main", False)], str(self.repo() / "blobs" / sha(NEW))))

    def test_a_row_with_a_revision(self):
        self.on_hub = {"main": NEW, R3: OLD}
        self.put(R2, NEW, main=True)
        self.measure(NEW)
        self.launch(R3)
        self.assertEqual((self.fetched, self.pushed[0]), ([(R3, False)], (str(self.repo() / "blobs" / sha(OLD)), sha(OLD))))

    def test_the_copies_of_a_row(self):
        entry = self.put(R1, OLD, main=True)
        self.put(R2, b"else", name="other", main=True)
        self.measure(OLD, since="2026-11-01")
        copies = self.rc.cell_copies(REPO, "litert-lm", NAME)
        self.assertEqual([(c.local, c.sha, c.why) for c in copies], [(str(entry), sha(OLD), "")])
        self.measure(NEW)
        copy = self.rc.cell_copies(REPO, "litert-lm", NAME)[0]
        self.assertEqual((copy.local, copy.sha), (None, None))
        self.assertIn("another version is here", copy.why)

    def test_an_onnx_folder_by_its_commit(self):
        folder = "cpu/int4"
        data = {"genai_config.json": b"{}", "model.onnx": b"weights"}
        other = sha(b"a hash of another kind")
        for name, body in data.items():
            blob = self.repo() / "blobs" / sha(body)
            if name == "model.onnx":
                store = self.hub / "blobs" / other[:2] / other
                store.parent.mkdir(parents=True)
                store.write_bytes(body)
                blob.parent.mkdir(parents=True, exist_ok=True)
                blob.symlink_to(store)
            self.put(R1, body, name=f"{folder}/{name}", blob=blob)
        copies = self.rc.cell_copies(REPO, "onnxruntime-genai", folder, R1)
        self.assertEqual({os.path.basename(c.path): c.sha for c in copies}, {n: sha(b) for n, b in data.items()})
        self.assertTrue(all(c.local for c in copies))
        # a row that names another commit whose registered files are these
        registry = {"recipes": [{"model_id": REPO, "folder": folder, "revision": R2, "files": {
            n: {"sha256": sha(b), "bytes": len(b)} for n, b in data.items()}}]}
        with mock.patch.object(self.rc.ortgenai_recipe, "load_registry", lambda: registry):
            self.put(R3, b"{}", name=f"{folder}/genai_config.json")     # another commit, with half of the folder
            self.put("0" * 40, b"{}", name=f"{folder}/genai_config.json")
            self.put("0" * 40, b"others!", name=f"{folder}/model.onnx")   # and one with other bytes, listed first
            copies = self.rc.cell_copies(REPO, "onnxruntime-genai", folder, R2)
            self.assertEqual([os.path.basename(c.path) for c in copies if c.local], sorted(data))
            with mock.patch.object(self.rc, "no_send_window", return_value="02:00-07:00"), \
                    mock.patch.object(self.rc.ortgenai_recipe, "folder_files", lambda local, digest: local), \
                    mock.patch.object(self.rc, "host_stage", lambda *a: contextlib.nullcontext()):
                launch = lambda commit: self.rc.resolve_ortgenai_folder(REPO, folder, commit)[0]  # noqa: E731
                self.assertEqual({os.path.realpath(os.path.join(launch(R2), n)) for n in data}, {c.local for c in copies})
                self.assertEqual(launch(R1), str(self.repo() / "snapshots" / R1 / folder))
                (self.repo() / "blobs" / sha(b"weights")).unlink()
                self.assertFalse(all(c.local for c in self.rc.cell_copies(REPO, "onnxruntime-genai", folder, R2)))
                with self.assertRaisesRegex(SystemExit, "not a GenAI folder"):
                    launch(R2)
        self.recipes.write_text(json.dumps(registry))
        self.assertEqual(mf.find(REPO, f"{folder}/genai_config.json", R2).state, mf.HERE)


class Job(Cache):
    """scripts/dashboard_job.py: the words for a file that is not here, and the USB disk's gate."""

    def setUp(self):
        super().setUp()
        import dashboard_job
        self.job = dashboard_job
        self.cells = self.top / "week.cells"
        self.enterContext(mock.patch.object(dashboard_job, "HUB_CACHE", str(self.hub)))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def test_a_night_names_the_file_and_why(self):
        self.cells.write_text(f"android litert-lm {REPO} short-chat backend=cpu file={NAME}\n"
                              "android litert-lm org/none short-chat backend=cpu file=gone.litertlm\n")
        self.put(R1, NEW)
        self.measure(OLD)
        names, rest = self.job.host_lacks(str(self.cells))
        self.assertEqual((len(names), rest), (2, False))
        self.assertIn(f"org_model_{NAME} (another version is here", names[0])
        self.assertEqual(names[1], "org_none_gone.litertlm")
        self.put(R2, OLD)
        self.put(R3, b"else", name="other", main=True)
        self.assertEqual(self.job.host_lacks(str(self.cells)), (["org_none_gone.litertlm"], True))

    def test_the_disk_of_the_measured_copy_counts_and_no_other(self):
        disk = self.top / "disk"
        disk.mkdir()

        def far(revision, data, name):
            there, blob = disk / sha(data), self.repo() / "blobs" / sha(data)
            there.write_bytes(data)
            blob.parent.mkdir(parents=True, exist_ok=True)
            blob.symlink_to(there)
            return self.link(revision, blob, name)
        self.cells.write_text(f"android litert-lm {REPO} short-chat backend=cpu file={NAME}\n")
        self.put(R1, OLD)
        far(R2, NEW, NAME)                                  # a newer version, on the disk
        far(R2, b"a file no row names", "other.litertlm")
        self.main(R2)
        self.measure(OLD)
        wanted = self.job.cells_files_wanted([str(self.cells)])
        self.assertEqual(self.job.hub_files_on(wanted, str(disk), str(self.hub)), ({}, []))
        self.measure(NEW, since="2026-12-20")
        self.assertEqual(self.job.hub_files_on(wanted, str(disk), str(self.hub)), ({REPO: len(NEW)}, []))
        disk.rename(self.top / "disk-gone")
        self.assertEqual(self.job.hub_files_on(wanted, str(disk), str(self.hub)),
                         ({}, [str(self.repo() / "snapshots" / R2 / NAME)]))
        (self.top / "disk-gone").rename(disk)
        self.measure(b"a version this host lacks", since="2026-12-21")
        self.assertEqual(self.job.hub_files_on(wanted, str(disk), str(self.hub)), ({}, []))


    def test_the_disk_with_no_record(self):
        disk = self.top / "disk"
        disk.mkdir()
        self.put(R1, OLD)
        (disk / "new").write_bytes(NEW)
        entry = self.link(R2, disk / "new", main=True)
        for revision in (R1, R2):
            (disk / revision).write_bytes(b"by commit")
            self.link(revision, disk / revision, repo="org/bycommit")
        wanted = {REPO: [NAME], "org/bycommit": [NAME]}
        ask = lambda: self.job.hub_files_on(wanted, str(disk), str(self.hub))  # noqa: E731
        self.assertEqual(ask(), ({REPO: len(NEW), "org/bycommit": 2 * len(b"by commit")}, []))
        disk.rename(self.top / "disk-gone")
        on, gone = ask()
        self.assertEqual((on, str(entry) in gone, len(gone)), ({}, True, 3))
        self.main(R1)
        self.assertEqual(len(ask()[1]), 2)


class Prefetch(Cache):
    """scripts/prefetch_models.py: bytes that are here under another commit are not counted, and not missed offline."""

    def setUp(self):
        super().setUp()
        import prefetch_models
        self.p = prefetch_models
        self.target = prefetch_models.Target(REPO, (NAME,), NAME)

    def test_offline_unknown_hash_is_no_hit(self):
        self.measure(OLD)
        self.put(R1, b"x" * len(OLD), blob=self.repo() / "blobs" / "unknown")
        with mock.patch.object(mf, "SMALL", 1):
            self.assertEqual(self.p.offline_status(self.hub, self.target, {NAME: len(OLD)}, None)[0], "missing")

    def test_offline(self):
        self.put(R1, OLD, main=True)
        ask = lambda: self.p.offline_status(self.hub, self.target, {NAME: len(OLD)}, None)  # noqa: E731
        self.assertEqual(ask(), ("cached (recorded sizes)", "0", self.repo() / "snapshots" / R1))
        self.put(R2, b"else", name="other", main=True)
        self.assertEqual(ask(), ("missing", str(len(OLD)), None))      # no record: refs/main decides
        (self.repo() / "refs" / "main").unlink()
        self.assertEqual(ask()[0], "unverified (no cached ref)")
        self.measure(OLD, since="2026-11-01")
        self.assertEqual(ask(), ("cached (recorded sizes)", "0", self.repo() / "snapshots" / R1))
        self.measure(NEW)
        self.assertEqual(self.p.offline_status(self.hub, self.target, {NAME: len(NEW)}, None)[:2], ("missing", str(len(NEW))))

    def test_offline_mlx_folder(self):
        target = self.p.Target(REPO, self.p.MLX_PATTERNS, "config.json")
        for name in ("config.json", "tokenizer.json", "model.safetensors"):
            self.put(R1, name.encode(), name=name)
            self.measure(name.encode(), name=name)
        self.put(R2, b"config.json", name="config.json", main=True)   # a later look at the settings alone
        self.put(R3, b"other weights", name="model.safetensors")
        status, amount, folder = self.p.offline_status(self.hub, target, {}, None)
        self.assertEqual((status, amount, folder), ("cached (manifest unverified)", "0", self.repo() / "snapshots" / R1))
        for name in ("config.json", "tokenizer.json", "model.safetensors"):   # a folder with every name, other weights
            self.put("0" * 40, b"other weights" if name == "model.safetensors" else name.encode(), name=name)
        self.assertEqual(self.p.offline_status(self.hub, target, {}, None)[2], folder)
        (self.repo() / "blobs" / sha(b"model.safetensors")).write_bytes(b"cut")
        self.assertEqual(self.p.offline_status(self.hub, target, {}, None)[0], "missing")

    def test_live(self):
        self.put(R1, OLD, main=True)
        plan = self.p.live_plan(self.hub, self.target, (R2, {NAME: len(OLD)}, {NAME: sha(OLD)}))
        self.assertEqual((plan.missing, plan.fetch), ({NAME: len(OLD)}, {}))
        plan = self.p.live_plan(self.hub, self.target, (R2, {NAME: len(NEW)}, {NAME: sha(NEW)}))
        self.assertEqual((plan.missing, plan.fetch), ({NAME: len(NEW)}, {NAME: len(NEW)}))

    def test_offline_pinned_commit(self):
        target = self.p.Target(REPO, (NAME,), NAME, revision=R1)
        self.put(R2, OLD, main=True)
        self.assertEqual(self.p.offline_status(self.hub, target, {NAME: len(OLD)}, None)[0], "missing")
        self.tracked.write_text(json.dumps([{"repo": REPO, "file": NAME, "revision": R1, "sha256": sha(OLD),
                                             "bytes": len(OLD)}]))
        self.assertEqual(self.p.offline_status(self.hub, target, {NAME: len(OLD)}, None)[0], "cached (recorded sizes)")

    def prefetch(self, moved=None, cut=False, again=None):
        """A whole prefetch of one row with two files: NAME is missing here and config.json is here at R1 (cut: NAME is here
        too short, and config.json has its bytes here and no link in R1's folder).
        `moved`: {file: bytes} of the commit R2 made on the Hub during the download -> [(names, forced)] asked."""
        hub = {R1: {NAME: OLD, "config.json": b"settings"}, R2: moved, R3: again}
        self.head, asked = R1, []

        def info(repo, revision, files_metadata, timeout):
            return types.SimpleNamespace(sha=self.head, siblings=[types.SimpleNamespace(
                rfilename=name, size=len(data), blob_id=hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest(),
                lfs=types.SimpleNamespace(sha256=sha(data)) if name == NAME else None) for name, data in hub[self.head].items()])

        def blob(name, data):
            return self.repo() / "blobs" / (sha(data) if name == NAME else hashlib.sha1(
                b"blob %d\0" % len(data) + data).hexdigest())

        def download(repo_id, revision, cache_dir, allow_patterns, force_download):
            self.head = R3 if again and asked else R2 if moved else R1
            asked.append((sorted(allow_patterns), force_download))
            for name in allow_patterns:
                data = hub[self.head][name]
                if force_download:
                    blob(name, data).write_bytes(data)
                if not os.path.lexists(self.repo() / "snapshots" / self.head / name):
                    self.put(self.head, data, name=name, blob=blob(name, data))
            self.main(self.head)
        self.put(R3 if cut else R1, b"settings", name="config.json", blob=blob("config.json", b"settings"))
        self.main(R1)
        if cut:
            self.put(R1, OLD)
            blob(NAME, OLD).write_bytes(OLD[:3])
        row = types.SimpleNamespace(target=self.p.Target(REPO, (NAME, "config.json"), NAME))
        self.said = io.StringIO()
        with contextlib.redirect_stdout(self.said), mock.patch.multiple(
                self.p, runtime_cache=lambda *a, **k: None, runner_cache=lambda row, cache: self.hub,
                print_row=lambda *a: None, report_volumes=lambda *a: True):
            self.assertEqual(self.p.prefetch([row], self.hub, types.SimpleNamespace(model_info=info), download, [None]), 0)
        return asked

    def test_a_prefetch_with_no_commit_meanwhile(self):
        self.assertEqual(self.prefetch(), [([NAME], False)])
        self.assertNotIn("NOT THE RECORDED FILE", self.said.getvalue())

    def test_the_app_loads_another_file_than_the_recorded(self):
        self.measure(NEW)
        self.assertEqual(self.prefetch(), [([NAME], False)])   # the sitting measures what the app loads, and says so
        said = self.said.getvalue()
        self.assertEqual(said.count("NOT THE RECORDED FILE"), 1)
        self.assertIn(f"NOT THE RECORDED FILE: {REPO} {NAME}: the app loads the Hub's main, so this sitting measures sha256 "
                      f"{sha(OLD)[:8]}…; the record names sha256 {sha(NEW)[:8]}…", said)
        self.assertIn("All Hub inputs present.", said)

    def test_the_app_loads_the_recorded_file(self):
        self.measure(OLD)
        self.prefetch()
        self.assertNotIn("NOT THE RECORDED FILE", self.said.getvalue())

    def test_which_files_are_not_the_recorded_ones(self):
        small = hashlib.sha1(b"blob 2\0{}").hexdigest()
        self.measure(OLD)
        self.measure(b"{}", name="config.json", git_id=small)
        target = self.p.Target(REPO, (NAME, "config.json"), NAME)
        sizes = {NAME: 1, "config.json": 2, "README.md": 3}
        same = R2, sizes, {NAME: sha(OLD), "config.json": small, "README.md": R3}
        self.assertEqual(self.p.replaced(target, same), [])
        line, = self.p.replaced(target, (R2, sizes, {**same[2], NAME: sha(NEW)}))
        self.assertIn(f"{NAME}: the app loads", line)
        line, = self.p.replaced(target, (R2, sizes, {**same[2], "config.json": R1}))
        self.assertIn("config.json: the app loads the Hub's main, so this sitting measures git id 11111111…", line)
        self.assertIn(f"git id {small[:8]}…", line)
        self.assertEqual(self.p.replaced(self.p.Target(REPO, (NAME,), NAME, revision=R1), (R2, sizes, {NAME: sha(NEW)})), [])

    def test_a_second_commit_meanwhile(self):
        same = {NAME: OLD, "config.json": b"settings"}
        with self.assertRaisesRegex(RuntimeError, "revision changed during prefetch"):
            self.prefetch({**same, "README.md": b"more"}, again={**same, "README.md": b"still more"})

    def test_a_commit_meanwhile_that_leaves_the_files_as_they_are(self):
        self.assertEqual(self.prefetch({NAME: OLD, "config.json": b"settings", "README.md": b"more"})[-1],
                         (["config.json", NAME], False))
        self.assertTrue((self.repo() / "snapshots" / R2 / "config.json").is_file())   # where the app looks

    def test_a_commit_meanwhile_that_changes_a_file(self):
        for name, moved in ((NAME, {NAME: NEW, "config.json": b"settings"}),
                            ("config.json", {NAME: OLD, "config.json": b"others!!"}), (NAME, {"config.json": b"settings"})):
            with self.subTest(name, moved=len(moved)), self.assertRaisesRegex((RuntimeError, KeyError), name):
                self.prefetch(moved)
            shutil.rmtree(self.hub)

    def test_only_a_cut_file_is_fetched_by_force(self):
        self.assertEqual(self.prefetch(cut=True), [([NAME], True), (["config.json"], False)])


class Compare(Cache):
    """scripts/compare.py: the selected content under another commit than the model list pins."""

    def test_the_same_bytes_under_a_later_commit(self):
        import compare
        self.enterContext(mock.patch.dict(os.environ, {"BENCH_MODELS_DIR": str(self.top / "models")}))
        file = {"runtime": "litert-lm", "repo": REPO, "model_id": REPO, "file": NAME, "shards": 1, "revision": R1,
                "sha256": sha(OLD), "bytes": len(OLD), "ref": REPO}
        self.put(R3, NEW)
        self.assertIsNone(compare.published_source(file))
        self.put(R2, OLD)
        self.assertEqual(compare.published_source(file), self.repo() / "snapshots" / R2)
        self.put(R1, OLD)
        self.assertEqual(compare.published_source(file), self.repo() / "snapshots" / R1)


if __name__ == "__main__":
    unittest.main()
