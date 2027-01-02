"""Small rows from the page, without programs, downloads or raw records."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from next import to_count as count
from next.page import contract
from next.tests.test_choose import run, sample, LISTS

DEVICES = {"linux-cpu": {"answers": {"max_gb": 4}}, "winpc": {"answers": {"max_gb": 9.5}}}


def file(letter, size, kind="gguf", width="4"):
    name = "" if kind == "mlx" else letter + ".gguf"
    return {"mark": "sha256:" + letter * 64, "model": "finch", "kind": kind, "bytes": size,
            "from": "hf:org/" + letter + "/" + name, "revision": "1" * 40, "facts": {"bits": width}}


def bits(width):
    group = dict(widths={str(width): 1}, bpw=width, weights=10)
    return dict(groups=dict(body=group, embedding=group), read_from="org/finch")


class Shipped(unittest.TestCase):
    def test_inventory_with_shipped_schedule_and_lists(self):
        devices = json.loads((count.ROOT / "ops/dashboard-v1/schedule.json").read_bytes())["devices"]
        lists = count.read_lists.read(count.make.HERE / "lists")
        launches = []
        for runtime, name in (("llama.cpp", "gguf/Q4_0"), ("mlx", "mlx/LFM2.5-230M-MLX-4bit")):
            f = lists["files"]["lfm2.5-230m/" + name]
            launches.append(run(runtime, runtime, mark=f["mark"], machine="Mac17,14", processor="gpu",
                                model=f["model"], task="native-benchmark-1024x256", passes=[sample(100) for _ in range(3)]))
        view, _, _ = count.choose.choose(launches, lists, count.make.options(lists), made={"at": "2026-02-02T12:00:00Z"})
        self.assertEqual(contract.faults(view), [])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "view.json"
            path.write_text(json.dumps(view))
            # A file that the list has measured beside another is counted first, and comes and goes with the list: Plans tests it.
            with patch.object(count, "beside", return_value=()):
                files = count.inventory(devices, path)
        self.assertEqual({f["runtime"]: f["systems"] for f in files},
                         {"llama.cpp": ["windows"], "mlx-swift": ["wsl"]})


class Plans(unittest.TestCase):
    def setUp(self):
        self.lists = count.read_lists.Lists()
        self.lists["runtimes"] = {"mlx-swift": {"kinds": ["mlx"]}}
        self.lists["files"] = self.lists._marks
        self.view = dict(rows=[], numbers={}, views=[dict(id="new"), dict(id="day")])
        self.models, self.counts = [], {}
        self.bits = {c * 64: bits(4) for c in "abcdef"}
        self.known = set(self.bits)
        self.public = {"org/folder"} | {"org/" + c for c in "abcdef"} | {f"org/{c}/{c}.gguf" for c in "abcdef"}
        for name, found in (("known_files", self.known), ("known_names", self.public)):
            probe = patch.object(count.answers.maths, name, return_value=found)
            probe.start()
            self.addCleanup(probe.stop)

    def add(self, f, speed=100, other=90, reasons=("unchecked",), rt="llama.cpp", checked=None):
        self.lists._marks[f["mark"]] = f
        cells = {}
        for runtime, mark, value, why in ((rt, f["mark"], speed, list(reasons)), ("other", "x", other, [])):
            if value is None:
                continue
            i = len(self.view["numbers"]) + 1
            self.view["numbers"][str(i)] = dict(runtime=runtime, file=dict(mark=mark), uncoloured=why,
                                                values={"decode_tps": dict(v=value)}, checked=checked if runtime == rt else True)
            cells[runtime] = dict(show={v: {"decode_tps": i} for v in ("new", "day")})
        self.view["rows"].append(dict(id=str(len(self.view["rows"])), model="finch", cells=cells))

    def plans(self):
        with patch.object(count.answers.model_bits, "hub_files", side_effect=AssertionError), \
                patch.object(count.answers, "installed", side_effect=AssertionError):
            return list(count.plans(self.view, self.lists, self.models, self.bits, self.counts, DEVICES))

    def test_saved_page_needs_no_raw_records(self):
        self.add(file("a", 9))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "view.json"
            path.write_text(json.dumps(self.view))
            with patch.object(count.read, "read", side_effect=AssertionError), \
                    patch.object(count.choose, "choose", side_effect=AssertionError), \
                    patch.object(count.read_lists, "read", return_value=self.lists), \
                    patch.object(count.board, "_tracked_models", return_value=[]):
                one, = count.inventory(DEVICES, path)
                self.assertEqual(one["ref"], "org/a/a.gguf")
                self.view["numbers"]["1"]["uncoloured"] = ["estimate"]
                path.write_text(json.dumps(self.view))
                with self.assertRaises(ValueError) as error:
                    count.inventory(DEVICES, path)
                self.assertIn("uncoloured", str(error.exception))
                for number in self.view["numbers"].values():
                    number["checked"] = True
                path.write_text(json.dumps(self.view))
                self.assertEqual(count.inventory(DEVICES, path), [])

    def test_page_fields_and_distinct_revisions(self):
        sample_path = count.make.HERE / "page/samples/01-night.json"
        with patch.object(sys, "argv", ["to_count.py", "--view", str(sample_path)]), \
                contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()) as out, \
                self.assertRaises(SystemExit) as exit:
            count.main()
        self.assertEqual(exit.exception.code, 2)
        self.assertIn("uncoloured", err.getvalue())
        self.assertFalse(out.getvalue())

        first = file("a", 30, "mlx")
        other = dict(first, mark="sha256:" + "b" * 64, revision="2" * 40)
        for f in (first, other, dict(first, mark="name:org/a", revision=""), dict(other, mark="sha256:" + "c" * 64, bytes=0)):
            self.add(f, rt="mlx-swift")
        plans = self.plans()
        self.assertEqual({f["mark"]: f["rows"] for f in plans}, {k: 1 for k in self.lists._marks})
        self.assertEqual({f["mark"] for f in plans if f["owner"]}, {first["mark"], other["mark"]})

        with tempfile.TemporaryDirectory() as folder, patch.object(count.read_lists, "read", return_value=self.lists):
            path = Path(folder) / "view.json"
            n = self.view["numbers"]["1"]
            cell = self.view["rows"][0]["cells"]["mlx-swift"]
            for obj, key in ((n, "uncoloured"), (n["file"], "mark"), (cell, "show"),
                             (cell["show"]["new"], "decode_tps"), (n["values"]["decode_tps"], "v")):
                with self.subTest(key=key):
                    saved = obj.pop(key)
                    path.write_text(json.dumps(self.view))
                    obj[key] = saved
                    with self.assertRaisesRegex(ValueError, key):
                        count.inventory(DEVICES, path)

    def test_name_and_pin_share_rows(self):
        folder = file("c", 30, "mlx")
        name = dict(folder, mark="name:org/c", bytes=0, revision="")
        for f in (name, folder, name):
            self.add(f, rt="mlx-swift")
        self.lists._marks[name["mark"]] = folder  # An explicit alias in the file list.
        one, = self.plans()
        self.assertEqual((one["mark"], one["rows"], one["bytes"]), (folder["mark"], 3, 30))
        self.assertFalse(one["waiting"])

    def test_order_and_shared_reference(self):
        for f in [file("a", 9e9), file("b", 7e9), file("b", 7e9), file("c", 2e9)]:
            self.add(f)
        self.bits["d" * 64] = bits(8)
        small, right = file("d", 3e9, "mlx", "8"), file("e", 6e9, "mlx")
        for f in (small, right):
            self.lists._marks[f["mark"]] = f
        files = self.plans()
        self.assertEqual([(f["sha256"][0], f["owner"], f["rows"]) for f in files],
                         [("e", "wsl", 4), ("b", "windows", 2), ("c", "linux-cpu", 1), ("a", "windows", 1)])
        self.assertEqual(files[1]["pair"], right["mark"])
        self.assertNotIn('"asset"', json.dumps(files))
        self.assertEqual(files[2]["systems"], ["linux-cpu", "windows"])
        self.lists._marks[right["mark"]]["also"] = ["sha256:" + "f" * 64]
        self.counts["sha256:" + "f" * 64] = {"ok": True}
        self.assertEqual(len(self.plans()), 3)

    def test_a_file_that_is_measured_beside_another_comes_first(self):
        """It has no place on the page yet, and gets none before its answers are checked."""
        self.lists["runtimes"]["llama.cpp"] = {"id": "llama.cpp", "kinds": ["gguf"]}
        new, mlx = file("b", 3e9), file("e", 6e9, "mlx")
        for f in (new, mlx):
            self.lists._marks[f["mark"]] = f
        self.add(file("a", 1e9))
        small, both = ("a", "linux-cpu", 1, mlx["mark"]), ("e", "wsl", 1, None)
        found = lambda: [(f["sha256"][0], f["owner"], f["rows"], f["pair"]) for f in self.plans()]
        self.assertEqual(found(), [small, both])
        new["beside_on"] = [{"machine": "Mac17,14", "processor": "gpu"}]
        self.assertEqual(found(), [("b", "linux-cpu", 0, mlx["mark"]), both, small])
        self.counts[mlx["mark"]] = {"ok": True}
        self.assertEqual(found(), [("b", "linux-cpu", 0, None), ("a", "linux-cpu", 1, None)])
        self.counts[new["mark"]] = {"ok": True}
        self.assertEqual(found(), [("a", "linux-cpu", 1, None)])
        self.lists.pop("files")
        self.assertEqual(list(count.beside(self.lists)), [])

    def test_counted_but_uncompared_and_only_the_model_list_knows_the_folder(self):
        f = file("a", 3)
        self.add(f, checked=True)
        self.counts[f["mark"]] = dict(ok=True, uncompared=True)
        mlx = dict(repo="org/folder", file="", revision="d" * 40, shards=1, set="w4e8",
                   sha256="f" * 64, runtime="mlx-swift", bytes=5, asset="other")
        self.models = [dict(id="finch", name="Finch", base="org/base", files=[mlx])]
        one, = self.plans()
        self.assertEqual(one["mark"], f["mark"])
        self.assertNotIn("asset", one)
        self.assertIsNone(one["owner"])
        self.assertIn("no comparable MLX", one["waiting"])
        # Once the page links the folder to this model, the pin still comes from the model list.
        known = dict(file("f", 0, "mlx"), revision="", **{"from": "hf:org/folder/"})
        self.lists._marks[known["mark"]] = known
        one, = self.plans()
        self.assertEqual((one["ref"], one["owner"]), ("org/folder", "linux-cpu"))
        self.assertNotIn("asset", one)

    def test_existing_comparison_then_lightest_runnable_mate(self):
        model = file("a", 9e9)
        self.add(model)
        for letter, width, length in (("b", 3, 10e9), ("c", 3.2, 5e9), ("d", 3.5, 6e9), ("e", 4, 4e9)):
            folder = file(letter, length, "mlx")
            self.lists._marks[folder["mark"]] = folder
            self.bits[letter * 64]["groups"]["body"]["bpw"] = width
        self.known.remove("c" * 64)
        chosen = {f["mark"]: f for f in self.plans()}
        self.assertEqual(chosen[model["mark"]]["pair"], "sha256:" + "d" * 64)
        self.assertEqual(chosen[model["mark"]]["alternatives"], {"sha256:" + "e" * 64: "linux-cpu"})
        self.assertEqual(len(chosen), 2)
        self.counts["sha256:" + "b" * 64] = {"ok": True}
        one, = self.plans()
        self.assertEqual((one["owner"], one["pair"]), ("windows", None))
        self.counts.clear()
        self.known.difference_update({"d" * 64, "e" * 64})
        one, = self.plans()
        self.assertIsNone(one["owner"])
        self.assertIn("no comparable MLX", one["waiting"])
        self.counts[model["mark"]] = {"ok": True, "uncompared": True}
        one, = self.plans()
        self.assertIsNone(one["owner"])
        self.assertIn("no comparable MLX", one["waiting"])

    def test_only_eligible_partners_of_the_same_size_travel_with_the_pair(self):
        self.add(file("a", 5e9))
        for letter, length in (("b", 6e9), ("c", 7e9), ("d", 3e9), ("e", 1e9), ("f", 10e9)):
            folder = file(letter, length, "mlx")
            self.lists._marks[folder["mark"]] = folder
        self.bits["e" * 64] = bits(8)
        model, mate = self.plans()
        self.assertEqual((model["pair"], mate["owner"]), (mate["mark"], "wsl"))
        self.assertEqual(model["alternatives"], {"sha256:" + "c" * 64: "wsl", "sha256:" + "d" * 64: "linux-cpu"})
        self.counts["sha256:" + "c" * 64] = dict(ok=True)
        model, = self.plans()
        self.assertIsNone(model["pair"])
        self.assertNotIn("alternatives", model)

    def test_only_the_close_unchecked_speeds(self):
        self.add(file("a", 1), 94.99, 100)
        self.add(file("b", 2), 95, 100)
        self.add(file("c", 3), other=None)
        self.add(file("d", 4), reasons=["unchecked", "passes"])
        self.add(file("e", 5), reasons=["answers"])
        self.add(file("f", 6), rt="another-program")
        one, tool = self.plans()
        self.assertEqual(one["bytes"], 2)
        self.assertIsNone(tool["owner"])
        self.assertIn(count.answers.nowhere(tool), tool["waiting"])

    def test_other_reasons_on_a_close_speed_and_veto_at_the_top(self):
        self.add(file("a", 9), 98, 100, ["passes", "unchecked"])
        self.add(file("b", 9), 100, 100, ["unchecked", "estimate"])
        self.add(file("c", 9), 99, 100)
        self.view["numbers"]["6"]["uncoloured"] = ["estimate"]
        one, = self.plans()
        self.assertEqual(one["mark"], "sha256:" + "a" * 64)

    def test_no_usable_comparison_waits_even_for_a_counted_file(self):
        a, b, mlx = file("a", 1), file("b", 2), file("c", 3, "mlx")
        self.add(a)
        self.add(b, checked=True)
        self.counts[b["mark"]] = dict(ok=True, uncompared=True)
        self.bits["c" * 64] = bits(8)
        self.lists._marks[mlx["mark"]] = mlx
        files = self.plans()
        self.assertEqual(len(files), 2)
        for entry in files:
            self.assertIsNone(entry["owner"])
            self.assertIn("no comparable MLX", entry["waiting"])
        self.bits["c" * 64] = bits(4)
        self.bits.pop("a" * 64)
        self.bits["b" * 64].update(experts=3)
        self.bits["b" * 64]["groups"]["body"]["widths"] = {"4": .7, "8": .3}
        self.assertEqual([x["owner"] for x in self.plans()], [None, None])

    def test_pin_and_name_must_both_be_known_to_the_worker(self):
        for c in "ab":
            self.add(file(c, 5e9, "mlx"), rt="mlx-swift")
        self.known.remove("a" * 64)
        self.public.remove("org/b")
        self.assertEqual([x["waiting"] for x in self.plans()], ["missing public pin"] * 2)

    def test_real_chooser(self):
        tables = count.read_lists.read(LISTS)
        view, _, _ = count.choose.choose([run("a", "reed", speed=100, mark="untested"),
                                           run("b", "ash", speed=60)], tables, {"orders": False})
        self.assertEqual({n["file"]["mark"] for _, n in count.held(view)}, {"untested"})

    def test_device_specific_file_has_no_asker_even_without_a_download(self):
        f = file("a", 1, "litertlm")
        f["from"] = "finch_qualcomm.litertlm"
        self.add(f, rt="litert-lm")
        plan, = self.plans()
        self.assertIn("waiting for a tool", plan["waiting"])
        self.assertIsNone(plan["owner"])


if __name__ == "__main__":
    unittest.main()
