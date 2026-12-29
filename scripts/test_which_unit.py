"""One machine has one unit, whichever program asks, and its serial number stands nowhere."""
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import which_unit

SCRIPTS = Path(__file__).resolve().parent
UUID, UDID = "12345678-90AB-CDEF-1234-567890ABCDEF", "00008110-000A1234567890AB"
SLOW = hashlib.pbkdf2_hmac("sha256", UDID.encode(), b"edge-llm-bench unit", 1_000_000).hex()[:10]


class Unit(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()) if hasattr(self, "enterContext") else self.held())
        which_unit.this_computer.cache_clear()
        self.addCleanup(which_unit.this_computer.cache_clear)

    def held(self):
        held = tempfile.TemporaryDirectory()
        self.addCleanup(held.cleanup)
        return held.name

    def program(self, name, text):
        (self.folder / name).write_text("#!/bin/sh\n" + text)
        (self.folder / name).chmod(0o755)

    def asked(self, *args, platform="darwin", **env):
        """What the shell runners get: one line, and nothing else on either stream."""
        run = subprocess.run([sys.executable, "-B", "-c", f"import sys; sys.platform = {platform!r}; import which_unit; which_unit.main()", *args],
                             cwd=SCRIPTS, capture_output=True, text=True,
                             env={"PATH": f"{self.folder}:/usr/bin:/bin", "EDGE_LLM_BENCH_DEVICE_IDS": str(self.folder / "ids.json"), **env})
        self.assertEqual((run.returncode, run.stderr), (0, ""))
        return run.stdout

    def test_a_mac_is_its_hardware_uuid(self):
        self.program("ioreg", f"""[ "$*" = "-rd1 -c IOPlatformExpertDevice" ] || exit 1
echo '  "IOPlatformSerialNumber" = "SERIAL1234"'
echo '  "IOPlatformUUID" = "{UUID}"'
""")
        self.assertEqual(self.asked(), hashlib.sha256(UUID.encode()).hexdigest()[:10] + "\n")
        self.assertEqual(self.asked(BENCH_UNIT="0123456789"), hashlib.sha256(UUID.encode()).hexdigest()[:10] + "\n")     # what a phone's runner left there

    def test_no_answer_is_an_empty_line(self):
        for text in ("exit 1\n", "echo nothing\n", """echo '  "IOPlatformUUID" = ""'\n"""):
            self.program("ioreg", text)
            self.assertEqual(self.asked(), "\n")

    @patch.object(sys, "platform", "linux")
    def test_linux_is_its_machine_id(self):
        with patch.object(Path, "read_text", return_value="abc123\n") as read:
            self.assertEqual({which_unit.this_computer() for _ in range(3)}, {hashlib.sha256(b"abc123").hexdigest()[:10]})
            read.assert_called_once()

    def test_an_iphone_is_its_udid_under_either_name(self):
        listed = {"result": {"devices": [{"identifier": "AAAA-1", "hardwareProperties": {}},
                                         {"identifier": "BBBB-2", "hardwareProperties": {"udid": UDID}}]}}
        self.program("xcrun", f"""while [ $# -gt 1 ]; do shift; done
cat > "$1" <<'END'
{json.dumps(listed)}
END
""")
        for device in (UDID, UDID.lower(), "BBBB-2", "bbbb-2"):
            self.assertEqual(self.asked("--iphone", BENCH_UDID=device, BENCH_UNIT="0123456789"), SLOW + "\n", device)
        for device in ("AAAA-1", "CCCC-3", ""):
            self.assertEqual(self.asked("--iphone", BENCH_UDID=device, BENCH_UNIT="0123456789"), "\n", device)
        self.program("xcrun", "exit 1\n")
        self.assertEqual(self.asked("--iphone", BENCH_UDID="BBBB-2"), "\n")
        for ids, said in (({"phone": {"coredevice": "BBBB-2", "udid": UDID}, "other": None}, SLOW), ({"phone": {"coredevice": "BBBB-2", "udid": "BBBB-2"}}, ""),
                          ({"phone": {"coredevice": 7, "udid": UDID}}, ""), ([], "")):
            (self.folder / "ids.json").write_text(json.dumps(ids))
            self.assertEqual(self.asked("--iphone", BENCH_UDID="BBBB-2"), said + "\n", ids)

    def test_a_phone_of_a_lab_keeps_the_digits_that_its_records_show(self):
        digest = hashlib.sha256(b"SERIAL1234").hexdigest()
        self.assertEqual({which_unit.of_digest(digest), which_unit.of_lab_phone("SERIAL1234")}, {digest[:10]})
        self.assertNotEqual(which_unit.of_number("SERIAL1234"), digest[:10])
        self.assertEqual(which_unit.of_number(" serial1234\n"), which_unit.of_number("SERIAL1234"))
        for nothing in (None, "", "SERIAL1234", digest[:10], 7):
            self.assertIsNone(which_unit.of_digest(nothing))
        for nothing in (None, "", " \n", 7):
            self.assertIsNone(which_unit.of_number(nothing))
            self.assertIsNone(which_unit.of_id(nothing))


if __name__ == "__main__":
    unittest.main()
