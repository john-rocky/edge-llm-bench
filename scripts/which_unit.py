#!/usr/bin/env python3
"""Which single machine a benchmark ran on: ten digits that every program writes the same way.

A computer has a random id of its own, and nobody can try all of those: the digits are the first ones of its SHA-256. A serial number
and the UDID of an iPhone are short enough to try, so they go through a slow hash. The phones of a lab keep the first digits of the
SHA-256 that their records already show (device.serialSha256).

    python3 scripts/which_unit.py                          this computer
    BENCH_UDID=... python3 scripts/which_unit.py --iphone  the iPhone with this UDID or this identifier of `xcrun devicectl list devices`

Where nothing can be read the answer is an empty line, and the records say nothing.
"""
import argparse
import functools
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path


def of_id(text):
    """A random id: the hardware UUID of a Mac, the machine-id of Linux, the MachineGuid of Windows (windows/run_job.ps1)."""
    text = text.strip() if isinstance(text, str) else ""
    return hashlib.sha256(text.encode()).hexdigest()[:10] if text else None


def of_number(number):
    """A serial number or a UDID."""
    number = number.strip().upper() if isinstance(number, str) else ""
    return hashlib.pbkdf2_hmac("sha256", number.encode(), b"edge-llm-bench unit", 1_000_000).hex()[:10] if number else None


def of_lab_phone(serial):
    """A phone of a lab, whose records already show the SHA-256 of its serial number."""
    return hashlib.sha256(serial.encode()).hexdigest()[:10] if serial else None


def of_digest(digest):
    """The same from a record that has the SHA-256 alone."""
    return digest[:10] if isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest) else None


def valid(unit):
    return isinstance(unit, str) and re.fullmatch(r"[0-9a-f]{10}", unit) is not None


@functools.lru_cache(maxsize=1)
def this_computer():
    try:
        if sys.platform == "darwin":
            said = subprocess.run(["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"], capture_output=True, text=True, timeout=10, check=True)
            found = re.search(r'"IOPlatformUUID" = "([^"]+)"', said.stdout)
            return of_id(found and found[1])
        if sys.platform.startswith("linux"):
            return of_id(Path("/etc/machine-id").read_text(encoding="utf-8"))
    except (OSError, ValueError, subprocess.SubprocessError):
        pass


def iphone(device):
    """An iPhone answers to its UDID and to an identifier that this Mac gave it. Only the UDID is the same on every Mac."""
    import device_ids

    def number(udid):
        return of_number(udid) if re.fullmatch(r"[0-9A-F]{8}-[0-9A-F]{16}|[0-9A-F]{40}", str(udid).strip().upper()) else None

    if unit := number(device):
        return unit
    try:
        known = {str(phone.get("coredevice")).upper(): phone.get("udid") for phone in device_ids.load().values() if isinstance(phone, dict)}
    except (OSError, ValueError, AttributeError):
        known = {}
    if unit := number(known.get(device.upper())):
        return unit
    try:
        with tempfile.TemporaryDirectory() as folder:
            listed = Path(folder, "devices.json")
            subprocess.run(["xcrun", "devicectl", "list", "devices", "--json-output", str(listed)], capture_output=True, timeout=30, check=True)
            for phone in json.loads(listed.read_text(encoding="utf-8"))["result"]["devices"]:
                if str(phone.get("identifier")).upper() == device.upper():
                    return number(phone["hardwareProperties"]["udid"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        pass


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--iphone", action="store_true")
    asked = parser.parse_args(argv)
    print((iphone(os.environ.get("BENCH_UDID", "")) if asked.iphone else this_computer()) or "")


if __name__ == "__main__":
    main()
