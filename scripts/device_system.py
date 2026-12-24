#!/usr/bin/env python3
"""Which system a device ran when it was measured: the columns security_patch and os_build of device-runs.csv, beside os_version.

An update of the system can move every speed on a device while no runtime changed, and it can keep the version, or the security
patch. "" = nobody wrote it down.
"""
import functools
import os
import re


def build_of(device, record_path=""):
    """The build number of the system in a record's `device`: the one it names (Android, since 2026-12-24). Apple's stands in the version,
    "27.0 (24A437)", or, for the iPhone app writes the version alone, in the session_provenance.txt of the record's campaign; that of
    Windows is the end of its version, "10.0.26200.9711"."""
    named, version = str(device.get("systemBuild") or ""), str(device.get("systemVersion") or "")
    if named:
        return named
    if device.get("systemName") in ("iOS", "macOS"):
        inside = re.search(r"\((?:Build )?(\w+)\)", version)
        return inside[1] if inside else _provenance_build(os.path.dirname(os.path.dirname(record_path)))
    end = re.search(r"Windows.* \d+\.\d+\.(\d+\.\d+)", version)
    return end[1] if end else ""


@functools.lru_cache(maxsize=None)
def _provenance_build(folder):
    try:
        with open(os.path.join(folder, "session_provenance.txt"), encoding="utf-8", errors="replace") as fh:
            found = set(re.findall(r"(?i)\bos ?build ?update(?:: *|=)(\w+)", fh.read()))      # Apple's tool words it in two ways
    except OSError:
        return ""
    return found.pop() if len(found) == 1 else ""       # two: the campaign went on after an update
