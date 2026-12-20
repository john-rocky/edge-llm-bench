#!/usr/bin/env python3
"""Add LiteRT-LM CPU delegate evidence to records from one Yardstick launch."""
import json
from pathlib import Path
import shutil
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from android.bench.parsers import litert_backend_conditions


def cpu_conditions(text):
    parsed = litert_backend_conditions(text, "cpu", None)
    # With no positive CPU delegation line, cpuKernels is null even if the
    # engine registered an accelerator or echoed its enable_ynnpack setting.
    return {"ynnpackMode": parsed["ynnpackMode"], "ynnpackLines": parsed["ynnpackLines"],
            "cpuKernels": None if parsed["cpuKernels"] == "unknown" else parsed["cpuKernels"]}


def annotate_records(output, console, offset):
    """Update only the records appended since offset, using the whole launch log."""
    if not output.exists():
        return  # The launch failed before writing any records.
    raw = output.read_bytes()
    if len(raw) == offset:
        return
    conditions = cpu_conditions(console.read_text(encoding="utf-8", errors="replace"))
    updated = []
    lines = raw[offset:].splitlines(keepends=True)
    for i, line in enumerate(lines):
        try:
            record = json.loads(line)
        except ValueError:  # JSONDecodeError, or UnicodeDecodeError when cut inside a character
            if i == len(lines) - 1 and not line.endswith(b"\n"):
                # A launch killed mid-write (timeout) leaves a partial last line: keep it
                # byte for byte, as the rest of the runner sees it, and annotate the records before it.
                updated.append(line)
                continue
            raise
        record["conditions"] = {**(record.get("conditions") or {}), **conditions}
        updated.append(json.dumps(record, ensure_ascii=False).encode("utf-8") + b"\n")

    # Preserve earlier captures byte for byte and replace the file atomically.
    with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as tmp:
        try:
            tmp.write(raw[:offset])
            tmp.writelines(updated)
            tmp.close()
            shutil.copymode(output, tmp.name)
            Path(tmp.name).replace(output)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


if __name__ == "__main__":
    annotate_records(Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]))
