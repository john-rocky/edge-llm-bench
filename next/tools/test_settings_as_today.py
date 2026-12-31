"""Compare the runner's Android commands with the phone bench."""
import json
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import test_settings

OLD = ("android/bench/phone_settings.py", "android/phone-settings.json", "android/engine-pins.json", "ops/dashboard-v1/schedule.json")
FLAGS = {"llama.cpp": "-t", "executorch": "--cpu_threads", "litert-lm": "--num_cpu_threads"}


def cases(pins, old):
    for runtime in FLAGS:
        tags = {tag.removesuffix("-snapdragon") for tag in pins[runtime]} | {pins["android_pins"][runtime]}
        for tag in sorted(tags):
            yield runtime, "cpu", tag, {}
            if runtime == "litert-lm":
                yield runtime, "gpu", tag, {}
        if runtime == "llama.cpp":
            scripts = {tag.removesuffix("-snapdragon"): row["script_settings"]
                       for tag, row in pins[runtime].items() if "script_settings" in row}
            # A change of threshold between two pins must show up too.
            edges = {f"b{old.llama_release_number(v['from']) - n}" for v in old.LLAMA_GPU.values() for n in (0, 1)}
            for tag in sorted(scripts.keys() | edges):
                yield runtime, "gpu", tag, scripts.get(tag)
                if tag in scripts:
                    yield runtime, "npu", tag, scripts[tag]


@unittest.skipUnless(all((ROOT / path).is_file() for path in OLD), "the Android bench, pins or schedule are absent")
class Phones(unittest.TestCase):
    setUpClass = classmethod(test_settings.Settings.setUpClass.__func__)
    setUp = test_settings.Settings.setUp
    launches, folder, records = test_settings.Settings.launches, test_settings.Settings.folder, test_settings.Settings.records

    def test_android(self):
        sys.path.insert(0, str(ROOT / "android/bench"))
        try:
            import phone_settings as old
        finally:
            sys.path.pop(0)
        pins = json.loads(Path(old.ENGINE_PINS).read_text(encoding="utf-8"))
        phones = old.LLAMA_CPU.keys() | old.EXECUTORCH_CPU.keys() | old.LLAMA_GPU.keys()
        compared = 0
        for phone in sorted(phones):
            for runtime, processor, tag, script in cases(pins, old):
                with self.subTest(phone=phone, runtime=runtime, processor=processor, release=tag):
                    line = dict(machine=phone, platform="android-arm64", runtime=runtime, processor=processor, release=tag,
                                file="*" if runtime == "executorch" else "qwen3-0.6b/", task="short-chat", asked="")
                    found = self.launches(line)
                    self.assertEqual(1, len(found), self.said.getvalue()[-500:])
                    build, command, env, folder, settings = found[0]
                    mask = old.cpu_mask(runtime, phone)
                    self.assertEqual(["taskset", mask] if mask else [], command[:2] if "taskset" in command else [])
                    if script is not None:
                        threads = script.get("threads", old.threads(runtime, processor, phone))
                        flag = FLAGS[runtime]
                        self.assertTrue(test_settings.holds(command, f"{flag} {threads}") if threads else
                                        not test_settings.holds(command, flag), command)
                        self.assertEqual(threads, settings.get("threads"))
                        self.assertEqual(script.get("GGML_HEXAGON_OPPOLL"), env.get("GGML_HEXAGON_OPPOLL"))
                    if runtime == "llama.cpp":
                        options = old.row_options(runtime, {}, phone, tag)
                        cpu_build = options.get("engine-build", "plain").removeprefix(tag + "-")
                        self.assertEqual(cpu_build if processor == "cpu" else "snapdragon", build)
                        snap = build == "snapdragon"
                        self.assertEqual(snap, any(w.endswith("/bin/llama-server") for w in command))
                        libs = old.library_folder(phone) if processor == "cpu" else ""
                        self.assertEqual(folder + ("/lib" if snap else "") + (":" + libs if libs else ""), env["LD_LIBRARY_PATH"])
                        onchip = old.llama_gpu_onchip(runtime, processor, phone, tag)
                        self.assertEqual("1" if onchip else None, env.get("GGML_OPENCL_FA_GMEM"))
                        self.assertEqual("HTP0" if processor == "npu" else None, env.get("GGML_HEXAGON_DEVICES"))
                        if processor == "cpu":
                            self.assertEqual(options.get("ubatch"), command[command.index("-ub") + 1] if "-ub" in command else None)
                    compared += 1
        self.assertGreater(compared, 0)


if __name__ == "__main__":
    unittest.main()
