#!/usr/bin/env python3
"""Which folder an Android llama.cpp run took its parts from: the record says it, and the number of a run on another build's part
carries that mark. No device, no adb."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import parsers  # noqa: E402
import run_cell as cell  # noqa: E402
from test_two_pass import answer, llama_console  # noqa: E402

HOME = cell.DEV_DIR
STAYED = "".join(f"load_tensors: CPU_Mapped {what} buffer size = 1.00 MiB\n" for what in ("model", "compute"))


def line(folder, name="cpu-android_armv9.0_1", part="CPU"):
    return f"load_backend: loaded {part} backend from {folder}/libggml-{name}.so\n"


def looked(*files):
    return "CPUPART " + " ".join(files) + " \n"


def record_of(tag, log="", exit_code=0, beside=False, sampled="", phone="none", file=""):
    """The record of one short-chat launch of a side build (tag None: the pinned one) whose server printed `log`, and what the
    runner said. The launch makes two passes, and both of its records say the same of its parts. exit_code 1: the server ended
    before it answered. sampled: the sampler's lines above the output. phone: its ro.product.model. file: the
    kind of the release's file that its setting chose ("-snapdragon")."""
    with tempfile.TemporaryDirectory(prefix="engine-parts-") as tmp:
        model = Path(tmp, "m.gguf")
        model.write_bytes(b"offline fixture")
        argv = ["run_cell.py", "--runtime", "llama.cpp", "--task", "short-chat", "--model-id", "o/m", "--runs", "1",
                "--file", str(model), "--out", tmp, "--serial", "NEVER-CONNECT", *(["--engine-build", tag] if tag else []),
                *(["--beside", tag] if beside else [])]
        answers = (None, None) if exit_code else (answer(), answer())
        snapdragon = ((tag or "") + file).endswith("-snapdragon")      # such a run counts only when its log keeps every buffer on the CPU
        console = sampled + llama_console(*answers, log=(STAYED if snapdragon else "") + log, code=exit_code, why="server ended" if exit_code else "ok")
        said = io.StringIO()
        with patch.object(sys, "argv", argv), patch.dict(os.environ, {}), \
             patch.object(cell, "ensure_model", return_value=("/m.gguf", str(model))), \
             patch.object(cell, "push_prompt", return_value=("/p.txt", 128)), patch.object(cell, "push_exact"), \
             patch.object(cell, "observed_engine", return_value=((tag or "b700") + file, "sha")), \
             patch.object(cell, "load_pins", return_value={}), patch.object(cell, "adb", return_value="present"), \
             patch.object(cell, "device_info", return_value={"systemName": "Android", "modelIdentifier": phone}), \
             patch.object(cell, "thermal_status", return_value=(0, "nominal")), \
             patch.object(cell, "screen_conditions", return_value={}), patch.object(cell, "cpu_policies", return_value={}), \
             patch.object(cell, "battery", return_value={"batteryLevel": 0.9, "batteryState": "charging"}), \
             patch.object(cell, "run_once", return_value=(console, exit_code, 371.0)), contextlib.redirect_stdout(said):
            ended = cell.main()
        found = [json.loads(p.read_text())["conditions"] for p in Path(tmp).glob("*.json")]
        first, second = ((c["engineParts"], c.get("protocolFlags", [])) for c in found)
        assert first == second, (first, second)
        return found[0], said.getvalue(), ended


class EngineParts(unittest.TestCase):
    def test_a_part_belongs_to_the_folder_of_its_build(self):
        own, flat = f"{HOME}/engines/b900", f"CPU {HOME}/libggml-cpu-android_armv9.0_1.so"
        for part, build, right in ((f"CPU {own}/lib/a.so", "b900", True), (f"CPU {own}/bin/a.so", "b900", True),
                                   (flat, None, True), (flat, "b900", False), (flat, "b900-snapdragon", False),
                                   (f"CPU {own}/lib/a.so", None, False), (f"CPU {own}/lib/a.so", "b90", False),
                                   (f"CPU {own}-snapdragon/lib/a.so", "b900", False),
                                   (f"CPU {own}/lib/a.so", "b900-snapdragon", False), (f"RPC {HOME}/r.so", "b900", False)):
            with self.subTest(part=part, build=build):
                self.assertEqual(parsers.llama_part_elsewhere([part], build) is None, right)

    def test_the_record_names_its_parts(self):
        lib = f"{HOME}/engines/b900/lib"
        said, _, ended = record_of("b900", line(lib, "rpc", "RPC") + line(lib) * 2, beside=True)
        self.assertEqual(said["engineParts"], [f"RPC {lib}/libggml-rpc.so", f"CPU {lib}/libggml-cpu-android_armv9.0_1.so"])
        self.assertEqual((said.get("protocolFlags", []), ended), ([], 0))
        said, _, ended = record_of(None)
        self.assertEqual((said["engineParts"], said.get("protocolFlags", []), ended), ([], [], 0))

    def test_the_sampler_names_the_part_the_tool_does_not(self):
        own, flat = (f"{folder}/libggml-cpu-android_armv9.0_1.so" for folder in (f"{HOME}/engines/b900/lib", HOME))
        said, _, ended = record_of("b900", beside=True, sampled=looked(flat, own) + looked(own))
        self.assertEqual((said["engineParts"], said.get("protocolFlags", []), ended), ([f"CPU {own}"], [], 0))
        for found in ((flat,), (own, flat)):
            said, _, ended = record_of("b900", beside=True, sampled=looked(*found))
            self.assertEqual((said["protocolFlags"], ended), (["engine-part-of-another-build"], 0))
        said, _, _ = record_of("b900", looked(flat))    # in the reply: not the sampler's
        self.assertEqual(said["engineParts"], [])

    def test_each_of_two_launches_is_read_by_itself(self):
        own, flat = (looked(f"{folder}/libggml-cpu-android_armv9.0_1.so") for folder in (f"{HOME}/engines/b900/lib", HOME))
        for first, second, flags in ((own, own, []), (flat, own, ["engine-part-of-another-build"]),
                                     (own, flat, ["engine-part-of-another-build"]), ("", own, ["engine-part-not-said"]),
                                     (own, "", ["engine-part-not-said"])):
            log = "".join(f"===LAUNCH {k}/2 {phase}===\n{line}===ENGINE_OUTPUT===\n[]\nEXIT_CODE=0\n"
                          for k, phase, line in ((1, "prefill", first), (2, "decode", second)))
            with self.subTest(first=first, second=second):
                self.assertEqual(len(parsers.llama_launch_parts(log)), 2)
                self.assertEqual(parsers.llama_part_flags(log, 0, "b900", "b900", beside=True)[0], flags)

    @unittest.skipUnless(sys.platform == "linux", "reads /proc")
    def test_the_sampler_reads_it_from_the_running_process(self):
        with tempfile.TemporaryDirectory(prefix="engine-parts-") as tmp:
            part, name = Path(tmp, "libggml-cpu-x.so"), f"llama-{uuid.uuid4().hex}"
            part.write_bytes(b"part" * 1024)
            tool = Path(tmp, name)
            tool.write_text(f"#!{sys.executable}\nimport mmap, time\n"
                            f"file = open({str(part)!r}, 'rb')\nheld = mmap.mmap(file.fileno(), 0, prot=mmap.PROT_READ)\n"
                            "time.sleep(4)\nprint('done')\n")
            tool.chmod(0o755)
            for called, lines in ((name, [f"CPUPART {part} "]), (f"executorch-{name}", [])):
                other = Path(tmp, called)
                if other != tool:
                    other.write_bytes(tool.read_bytes())
                    other.chmod(0o755)
                with patch.object(cell, "DEV_DIR", tmp):
                    shell = cell.sampler_shell(str(other), called, f"{tmp}/out.txt")
                out = subprocess.run(["sh", "-c", shell], capture_output=True, text=True).stdout
                sampled, _, printed = out.partition("===ENGINE_OUTPUT===")
                self.assertIn("done", printed)
                self.assertEqual([x for x in sampled.splitlines() if x.startswith("CPUPART")], lines)

    def test_another_builds_part_is_a_mark_on_the_number(self):
        said, printed, ended = record_of("b900", line(HOME))
        self.assertEqual((said["protocolFlags"], ended), (["engine-part-of-another-build"], 0))
        self.assertIn(f"llama.cpp took its CPU part from {HOME}, which is not the folder of b900: ", printed)

    def test_a_row_beside_the_pinned_one_has_to_say_it(self):
        for tag, beside, flags in (("b900", True, ["engine-part-not-said"]), ("b900", False, []), ("b900-snapdragon", False, [])):
            with self.subTest(tag=tag, beside=beside):
                said, _, ended = record_of(tag, beside=beside)
                self.assertEqual((said["engineParts"], said.get("protocolFlags", []), ended), ([], flags, 0))

    def test_the_part_belongs_to_the_file_the_phones_setting_chose(self):
        """A row that names no build, and a newer release beside it: this phone runs the Snapdragon file of both."""
        flat, pinned = f"{HOME}/libggml-cpu-android_armv9.2_2.so", cell.phone_settings.llama_release()
        for tag, beside in ((None, False), ("b99999", True)):
            own = f"{HOME}/engines/{tag or pinned}-snapdragon/lib/libggml-cpu.so"
            for found, flags in ((own, []), (flat, ["engine-part-of-another-build"]),
                                 (f"{HOME}/engines/{tag or pinned}/lib/libggml-cpu-android_armv9.2_2.so", [f"engine-part-of-another-build-{tag or pinned}"])):
                with self.subTest(tag=tag, found=found):
                    said, _, ended = record_of(tag, beside=beside, sampled=looked(found), phone="SM-S942Q", file="-snapdragon")
                    self.assertEqual((said["engineParts"], said.get("protocolFlags", []), ended), ([f"CPU {found}"], flags, 0))

    def test_a_release_without_a_part_for_the_phone_says_so(self):
        lost = "llama_model_load_from_file_impl: no backends are loaded. hint: use ggml_backend_load()\n"
        said, printed, _ = record_of("b900", lost, exit_code=1, beside=True)
        self.assertIn("no-cpu-part-for-this-phone", said["protocolFlags"])
        self.assertIn("llama.cpp b900 carries no CPU part for this phone, so the launch ended", printed)
        self.assertEqual(parsers.llama_part_flags("the reply says: no backends are loaded", 0, None, "b700"), ([], None))

    def test_llama_bench_names_its_rpc_part_where_it_has_no_cpu_part(self):
        text = line(f"{HOME}/engines/b900/lib", "rpc", "RPC") + "llama_bench: error: CPU backend is not loaded\n"
        self.assertEqual(parsers.llama_part_flags(text, 1, "b900", "b900", beside=True)[0], ["no-cpu-part-for-this-phone"])

    def test_an_older_log_of_the_snapdragon_file_keeps_its_number(self):
        flat, own = f"{HOME}/libggml-cpu-android_armv9.2_2.so", f"{HOME}/engines/b900-snapdragon/lib/libggml-cpu.so"
        for sampled, flags in (("", []), (looked(own), []), (looked(own, flat), ["engine-part-of-another-build"])):
            with self.subTest(sampled=sampled):
                text = f"{sampled}===ENGINE_OUTPUT===\n" + ("" if sampled == looked(own) else line(HOME, "cpu-android_armv9.2_2"))
                self.assertEqual(parsers.llama_part_flags(text, 0, "b900-snapdragon", "b900")[0], flags)


if __name__ == "__main__":
    unittest.main()
