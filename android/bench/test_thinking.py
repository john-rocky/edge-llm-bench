"""What the Android and Windows runners tell a model's chat template about thinking (run_cell.THINKING)."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "android" / "bench")]
import parsers  # noqa: E402
import run_campaign  # noqa: E402
import run_cell  # noqa: E402
import run_windows_matrix as windows  # noqa: E402

DEV = "/data/local/tmp/llmbench/models/"


def minicpm5_rows(task):
    """The tracked CPU pair as text rows. Only the GGUF filename identifies its family."""
    sample = ROOT / "scripts/testdata/nights/matrices/dashboard-tracked-v1-android-6.cells"
    for row in run_campaign.parse_cells(sample)[1]:
        opts = row["opts"]
        if (row["task"] == "native-benchmark-1024x256" and "MiniCPM5" in opts["file"]
                and opts.get("backend") != "gpu" and "beside" not in opts):
            text = {k: v for k, v in opts.items() if k not in ("regime", "context-tokens")}
            if task != "short-chat":
                text["context-tokens"] = "2048"
            yield dict(row, task=task, opts=text)


def expected_thinking(row):
    """Weekly text launches. A shared repository can identify the family only in file=."""
    name = (row["model_id"] + "_" + row["opts"]["file"]).lower()
    if "gemma-4" in name:
        return False if row["runtime"] == "llama.cpp" else None
    if any(family in name for family in ("qwen3.5-0.8b", "qwen3.5-2b", "qwen3.5-4b-3d-coder")):
        return False
    if any(family in name for family in ("minicpm5", "ornith-1.5", "qwen3.5")):
        return True
    return None  # Qwen3 and LFM3 keep the template default


class Words(unittest.TestCase):
    def test_the_words_of_each_runner(self):
        gguf, lm = DEV + "openbmb_MiniCPM5-2B-GGUF_MiniCPM5-2B-Q8_0.gguf", DEV + "litert-community_MiniCPM5-2B_MiniCPM5-2B_int8_v0200.litertlm"
        prompt = "/data/local/tmp/llmbench/prompts/short-chat.txt"
        on = run_cell.engine_command("llama.cpp", None, gguf, "short-chat", prompt, 128, None, 2048)[0]
        self.assertTrue(on.endswith(""" -st --chat-template-kwargs '{"enable_thinking":true}' --spec-type none"""), on)
        self.assertEqual(run_cell.llama_chat_conditions(gguf)["thinking"], True)
        lm_on = run_cell.engine_command("litert-lm", "cpu", lm, "short-chat", prompt, 128, None, 2048)[0]
        self.assertTrue(lm_on.endswith(" --enable_thinking=true --speculative_decoding=off"), lm_on)
        self.assertEqual(run_cell.litert_chat_conditions(lm_on), {"thinking": True})
        for name, value in (("Qwen3.5-0.8B-Q8_0.gguf", False), ("gemma-4-E2B-it-Q4_K_M.gguf", False), ("Qwen3.5-9B-Q8_0.gguf", True),
                            ("Qwen3.5-4B-3D-Coder_mixed_int4_ekv16384.litertlm", False), ("Qwen3.5-4B-Q4_K_M.gguf", True),
                            ("Qwen3-4B-Q4_K_M.gguf", None), ("LFM3-1.7B-Q4_K_M.gguf", None)):
            self.assertIs(run_cell.thinking(DEV + name), value, name)
            body = parsers.llama_server_request("q", run_cell.thinking(name))
            self.assertEqual(body.get("chat_template_kwargs"), None if value is None else {"enable_thinking": value})
        old = run_cell.engine_command("litert-lm", "cpu", DEV + "litert-community_gemma-4-E2B-it.litertlm", "short-chat", prompt, 128, None, 2048)[0]
        self.assertNotIn("enable_thinking", old)

    def test_the_mac_and_iphone_app_tells_minicpm5_what_the_table_says(self):
        swift = (ROOT / "ios/BenchmarkApp/Sources/Models/BenchmarkResult.swift").read_text(encoding="utf-8")
        body = swift.split("static func familyThinking", 1)[1].split("\n    }\n", 1)[0]
        self.assertIn('if id.contains("minicpm5") { return true }', body)
        self.assertIs(run_cell.thinking("MiniCPM5-2B-Q8_0.gguf"), True)

    def test_windows_quotes_both_words(self):
        for value in ("true", "false"):
            shell = run_cell.llama_thinking_flags(value == "true").split(" ", 1)[1]
            self.assertEqual(windows.THINKING_WORDS[shell], '"{\\"enable_thinking\\":%s}"' % value)


if __name__ == "__main__":
    unittest.main()
