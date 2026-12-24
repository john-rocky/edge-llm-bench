"""Offline checks of scripts/release_programs.py: a release's entries come out of a record that fits its files, or one sentence says why not."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import linux_engines
import release_programs as rp
import run_windows_matrix as rwm

ROOT = Path(__file__).resolve().parents[1]
LITERT, LLAMA = rp.LITERT, rp.LLAMA


def digest(n):
    return f"{n:064x}"


def windows_litert(tag="v9.1.0"):
    entry = {"tag": tag, "commit": "c" * 40, "engine_version": tag, "gpu_accelerator": "static-source", "built_with": "a script",
             "litert_lm_advanced_main_windows_sha256": digest(1), "dll_files": {"a.dll": digest(2), "b.dll": digest(3)}}
    read = {rp.LITERT_PROGRAM: digest(1), "a.dll": digest(2), "b.dll": digest(3), "another.txt": digest(4)}
    return {"runtime": LITERT, "tag": tag, "entries": {tag: entry}, "files": {tag: {n: {"sha256": d} for n, d in read.items()}}}


def windows_llama(tag="b99999", flavors=("cpu", "vulkan", "cuda")):
    entries, files = {}, {}
    for n, flavor in enumerate(flavors, 1):
        label, name = f"{tag}-win-{flavor}-x64", f"llama-{tag}-bin-win-{flavor}-x64.zip"
        address = f"https://example.com/download/{tag}/"
        entry = {"tag": tag, "flavor": flavor, "artifact": name, "url": address + name, "size": 100 + n, "sha256": digest(10 * n),
                 "llama_cli_sha256": digest(7), "llama_bench_files": {"llama-bench.exe": digest(8)},
                 "llama_server_files": {"llama-server.exe": digest(9)}, "dll_files": {"ggml.dll": digest(10 * n + 1)}}
        read = {name: (digest(10 * n), 100 + n), "llama-cli.exe": (digest(7), 5), "llama-bench.exe": (digest(8), 5),
                "llama-server.exe": (digest(9), 5), "ggml.dll": (digest(10 * n + 1), 5)}
        if flavor == "cuda":
            entry["cudart"] = {"artifact": "cudart.zip", "url": address + "cudart.zip", "size": 900, "sha256": digest(77)}
            read["cudart.zip"] = digest(77), 900
        entries[label] = entry
        files[label] = {n: {"sha256": d, "bytes": b} for n, (d, b) in read.items()}
    return {"runtime": LLAMA, "tag": tag, "entries": entries, "files": files}


def mac(runtime="mlx-swift", tag="9.1.0", pin="9.0.0"):
    """Two made-up programs from one commit, with the files read there."""
    import build_mac_beside as builder
    old = {"schema": 1, "recipe": "scripts/build_yardstick_mac.sh", "commit": "c" * 40, "code": digest(1),
           "program_sha256": digest(2), "xcode": "X1", "sdk": "S1", "built": "2025-01-01", "mlx-swift-lm": "a" * 40, runtime: pin}
    built = {**old, "runtime": runtime, runtime: tag, "program_sha256": digest(3), "pinned": old.copy()}
    files = {"pinned": {"sha256": digest(2)}, "yardstick": {"sha256": digest(3)}}
    if runtime == LLAMA:
        built.update(archive=builder.archive_of(tag), archive_sha256=digest(4), library_sha256=digest(5))
        files[builder.LIBRARY] = {"sha256": digest(5)}
    else:
        built["mlx-swift-revision"] = "b" * 40
    return {"runtime": runtime, "tag": tag, "entries": {tag: builder.entry_of(built)}, "files": {tag: files}, "build": built, "pinned": old}


def linux(runtime=LITERT, tag="v9.1.0"):
    return {"runtime": runtime, "tag": tag, "entries": {tag: dict(artifact="x.whl", artifact_sha256=digest(5), url="https://example.com/a/x.whl")}}


class Programs(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name in ("windows", "ops", "android", "records"):
            (self.root / name).mkdir()
        self.write("ops/local-paths.json", {"release_programs": str(self.root / "records")})
        self.write("android/engine-pins.json", {"android_pins": {LITERT: "v9.0.0", LLAMA: "b9000"}})
        self.write(rp.REGISTRY["windows"], {"windows_pins": {}, LITERT: {"v9.0.0": {"tag": "v9.0.0"}}, LLAMA: {"b9000-win-cpu-x64": {"tag": "b9000"}}})
        self.write(rp.REGISTRY["linux"], {LITERT: {"v9.0.0": {}}, LLAMA: {"b9000": {}}})

    def write(self, name, value):
        path = self.root / name
        path.write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")
        return path

    def keep(self, platform, record, name=None):
        return self.write(f"records/{name or f'{platform}-' + record['runtime'] + '-' + record['tag']}.json", record)

    def ask(self, runtime=LITERT, version="v9.1.0"):
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        out = rp.programs(self.root, runtime, version)
        self.assertEqual({p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}, before)      # it changes nothing
        return out

    def test_a_record_that_fits_gives_its_entries(self):
        self.keep("windows", windows_litert())
        self.assertEqual(self.ask(), {"windows": windows_litert()["entries"]})
        self.keep("linux", linux())
        self.assertEqual(self.ask(), {"windows": windows_litert()["entries"], "linux": linux()["entries"]})
        self.keep("windows", windows_llama())
        self.assertEqual(self.ask(LLAMA, "b99999"), {"windows": windows_llama()["entries"]})

    def test_without_a_record_a_machine_is_not_in_the_answer(self):
        self.assertEqual(self.ask(), {})
        self.keep("windows", windows_litert())
        self.assertEqual(self.ask(version="v9.2.0"), {})
        for value in ({}, [], "{"):
            self.write("ops/local-paths.json", value)
            self.assertEqual(self.ask(), {})

    def test_a_record_that_cannot_be_used_holds_its_own_machine_alone(self):
        self.keep("linux", linux())
        wrong = windows_litert()
        wrong["files"]["v9.1.0"]["a.dll"]["sha256"] = digest(9)
        self.keep("windows", wrong)
        self.assertEqual(self.ask(), {"linux": linux()["entries"],
                                      "windows": "no windows program of litert-lm v9.1.0: a.dll of v9.1.0 has another SHA-256 than its entry"})
        self.keep("windows", windows_litert())
        for change, words in (({"url": "http://example.com/a/x.whl"}, "x.whl has the address"), ({"url": "https://example.com/a/y.whl"}, "x.whl has the address"),
                              ({"artifact_sha256": "abc"}, "x.whl has no SHA-256")):
            wrong = linux()
            wrong["entries"]["v9.1.0"].update(change)
            self.keep("linux", wrong)
            got = self.ask()
            self.assertEqual(got["windows"], windows_litert()["entries"])
            self.assertTrue(got["linux"].startswith(f"no linux program of litert-lm v9.1.0: {words}"), got["linux"])

    def test_every_sum_and_size_is_that_of_the_file(self):
        zipped = "llama-b99999-bin-win-cpu-x64.zip"
        for name, make, change, words in (
                ("another program", windows_litert, lambda r, e, f: f[rp.LITERT_PROGRAM].update(sha256=digest(5)), "main_windows.exe of v9.1.0 has another SHA-256"),
                ("a file not read", windows_litert, lambda r, e, f: f.pop("b.dll"), "b.dll of v9.1.0 was not read"),
                ("nothing read", windows_litert, lambda r, e, f: r["files"].clear(), "was not read"),
                ("no sum", windows_litert, lambda r, e, f: e.pop("litert_lm_advanced_main_windows_sha256"), "v9.1.0 has no SHA-256 for litert_lm"),
                ("no libraries", windows_litert, lambda r, e, f: e.pop("dll_files"), "v9.1.0 names no dll_files"),
                ("another release", windows_litert, lambda r, e, f: e.update(tag="v9.0.0"), "v9.1.0 is of v9.0.0"),
                ("two entries", windows_litert, lambda r, e, f: r["entries"].update(more=e), "has the entries v9.1.0, more"),
                ("another archive", windows_llama, lambda r, e, f: f[zipped].update(sha256=digest(5)), "zip of b99999-win-cpu-x64 has another SHA-256"),
                ("a cut archive", windows_llama, lambda r, e, f: f[zipped].update(bytes=3), "zip of b99999-win-cpu-x64 has another size"),
                ("no size", windows_llama, lambda r, e, f: e.pop("size"), "has another size"),
                ("another command", windows_llama, lambda r, e, f: f["llama-cli.exe"].update(sha256=digest(5)), "llama-cli.exe of .* another SHA-256"),
                ("another bench", windows_llama, lambda r, e, f: f["llama-bench.exe"].update(sha256=digest(5)), "llama-bench.exe of .* another SHA-256"),
                ("another server", windows_llama, lambda r, e, f: f["llama-server.exe"].update(sha256=digest(5)), "llama-server.exe of .* another SHA-256"),
                ("no server", windows_llama, lambda r, e, f: e.pop("llama_server_files"), "names no llama_server_files"),
                ("no bench", windows_llama, lambda r, e, f: e.pop("llama_bench_files"), "names no llama_bench_files"),
                ("another address", windows_llama, lambda r, e, f: e.update(url=e["url"].replace("b99999", "b1")), "zip has the address"),
                ("a kind twice", windows_llama, lambda r, e, f: e.update(flavor="cuda"), "has entries for cuda, vulkan, cuda"),
                ("a kind nobody runs", windows_llama, lambda r, e, f: e.update(flavor="sycl"), "has entries for sycl"),
                ("no entries", windows_llama, lambda r, e, f: r["entries"].clear(), "has no entry")):
            record = make()
            change(record, next(iter(record["entries"].values())), next(iter(record["files"].values())))
            self.keep("windows", record)
            with self.subTest(name):
                got = self.ask(record["runtime"], record["tag"])["windows"]
                self.assertIsInstance(got, str)
                self.assertRegex(got, rf"^no windows program of {record['runtime']} {record['tag']}: .*{words}")
        cuda = windows_llama(flavors=("cuda",))
        cuda["files"]["b99999-win-cuda-x64"]["cudart.zip"]["sha256"] = digest(5)
        self.keep("windows", cuda)
        self.assertIn("cudart.zip of b99999-win-cuda-x64 has another SHA-256", self.ask(LLAMA, "b99999")["windows"])
        self.keep("windows", windows_litert("v9.3.0"), "windows-litert-lm-v9.1.0")
        self.assertIn("the record is of litert-lm v9.3.0", self.ask()["windows"])

    def test_the_words_name_no_path_of_this_host(self):
        for value in ("{", "[]", '"x"', {}, dict(windows_litert(), entries=["x"]), dict(windows_litert(), entries={"v9.1.0": "x"}), dict(windows_litert(), files=None)):
            self.write("records/windows-litert-lm-v9.1.0.json", value)
            got = self.ask()["windows"]
            self.assertRegex(got, "^no windows program of litert-lm v9.1.0: (its record|the record) ")
            self.assertNotIn(str(self.root), got)
        self.keep("windows", windows_litert())
        (self.root / rp.REGISTRY["windows"]).unlink()
        self.assertEqual(rp.programs(self.root, LITERT, "v9.1.0"), {"windows": "no windows program of litert-lm v9.1.0: its record or the registry cannot be read"})

    def test_a_release_on_record_needs_none(self):
        self.keep("windows", windows_litert())
        self.keep("windows", windows_llama())
        self.write(rp.REGISTRY["windows"], {LITERT: {"v9.1.0": {"tag": "v9.1.0"}}, LLAMA: {"b99999-win-cpu-x64": {"tag": "b99999"}}})
        self.assertEqual((self.ask(), self.ask(LLAMA, "b99999")), ({}, {}))

    def test_a_release_that_is_not_newer_than_the_pin_has_none(self):
        for tag in ("v9.0.0", "v8.12.0"):
            self.keep("windows", windows_litert(tag))
            self.assertEqual(self.ask(version=tag), {})
        self.keep("windows", windows_litert("v9.10.0"))
        self.assertTrue(self.ask(version="v9.10.0"))
        self.assertEqual((self.ask(version="v9.1.0-rc1"), self.ask("another", "v9.1.0")), ({}, {}))

    def test_mac_records_need_both_programs_and_the_right_pin(self):
        self.write("ops/beside-pins.json", {})
        arms = {"mlx-swift-lm": {"mac": {"mlx_swift": "9.0.0", "revision": "a" * 40}}, LLAMA: {"tag": "b9000"}}
        self.write("environment.lock.json", {"arms": arms})
        self.keep("windows", windows_llama())
        for runtime, tag, pin, key in (("mlx-swift", "9.1.0", "9.0.0", "mlx-swift"), (LLAMA, "b99999", "b9000", "llama.cpp-mac")):
            other = {"windows": windows_llama()["entries"]} if runtime == LLAMA else {}
            record = mac(runtime, tag, pin)
            self.keep("mac", record)
            self.assertEqual(self.ask(runtime, tag), {**other, "mac": record["entries"]})
            for field in record["files"][tag]:
                wrong = mac(runtime, tag, pin)
                wrong["files"][tag][field]["sha256"] = digest(99)
                self.keep("mac", wrong)
                got = self.ask(runtime, tag)
                self.assertIsInstance(got["mac"], str)
                self.assertRegex(got.pop("mac"), "^no mac program .* (SHA-256|framework)")
                self.assertEqual(got, other)
            self.keep("mac", mac(runtime, tag, "b8000" if runtime == LLAMA else "8.0.0"))
            self.assertIn("another pinned program", self.ask(runtime, tag)["mac"])
            self.write("ops/beside-pins.json", {key: record["entries"]})
            self.assertEqual(self.ask(runtime, tag), other)
            self.write("ops/beside-pins.json", {})
            self.keep("mac", mac(runtime, pin, pin))
            self.assertEqual(self.ask(runtime, pin), {})
        wrong = mac()
        wrong["entries"]["9.1.0"]["code"] = digest(99)
        self.keep("mac", wrong)
        self.assertIn("entry is not for this build", self.ask("mlx-swift", "9.1.0")["mac"])

    def test_the_real_entries_pass(self):
        """The newest Windows and Linux entries of both engines, with their own sums as the files' sums: nothing is asked that a real one lacks."""
        for runtime in (LITERT, LLAMA):
            pins = rp.read(ROOT / rp.REGISTRY["windows"])
            tag = rp.read(ROOT / "android/engine-pins.json")["android_pins"][runtime]
            entries = {label: e for label, e in pins[runtime].items() if e["tag"] == tag}
            files = {}
            for label, e in entries.items():
                sums = {rp.LITERT_PROGRAM: e.get("litert_lm_advanced_main_windows_sha256"), "llama-cli.exe": e.get("llama_cli_sha256")}
                sums.update({n: d for group in rp.GROUPS[runtime] for n, d in e[group].items()})
                files[label] = {n: {"sha256": d} for n, d in sums.items()}
                files[label].update({z["artifact"]: {"sha256": z["sha256"], "bytes": z["size"]} for z in (e, e.get("cudart")) if z and "artifact" in z})
            with self.subTest(runtime):
                self.assertTrue(entries)
                self.assertEqual(rp.entries_of("windows", runtime, tag, dict(runtime=runtime, tag=tag, entries=entries, files=files)), entries)
                entry = {tag: rp.read(ROOT / rp.REGISTRY["linux"])[runtime][tag]}
                self.assertEqual(rp.entries_of("linux", runtime, tag, dict(runtime=runtime, tag=tag, entries=entry)), entry)
        self.assertEqual((rp.LITERT_PROGRAM, rp.FLAVORS), (rwm.LITERT_EXE, set(rwm.LLAMA_FLAVOR.values())))

    def test_the_linux_record_is_the_publishers_listing(self):
        asset, said = linux()["entries"]["v9.1.0"], io.StringIO()
        with patch.object(rp, "ROOT", self.root), contextlib.redirect_stdout(said):
            with patch.object(linux_engines, "published", lambda runtime, tag: dict(asset)):
                self.assertEqual(rp.main(["linux", LITERT, "v9.1.0"]), 0)
            self.assertEqual(self.ask(), {"linux": {"v9.1.0": asset}})
            with patch.object(linux_engines, "published", lambda runtime, tag: dict(asset, artifact_sha256="")):
                self.assertEqual(rp.main(["linux", LITERT, "v9.2.0"]), 1)
            with patch.object(linux_engines, "published", side_effect=OSError("no answer")):
                self.assertEqual(rp.main(["linux", LITERT, "v9.2.0"]), 1)
        self.assertEqual(self.ask(version="v9.2.0"), {})
        self.assertIn("no linux program of litert-lm v9.2.0: OSError: no answer", said.getvalue())
        self.write("ops/local-paths.json", {})
        with self.assertRaisesRegex(ValueError, "names no folder"), patch.object(linux_engines, "published", lambda runtime, tag: dict(asset)):
            rp.look_up_linux(self.root, LITERT, "v9.1.0")


if __name__ == "__main__":
    unittest.main()
