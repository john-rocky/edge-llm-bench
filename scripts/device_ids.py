"""device_ids — this host's device ids (adb serials, iPhone UDIDs and CoreDevice ids), kept out of git.

ops/dashboard-v1/schedule.json names each phone by its key and leaves its id fields null. The ids live on the bench
host in a JSON file, ~/.config/edge-llm-bench/device_ids.json by default, or the file EDGE_LLM_BENCH_DEVICE_IDS names:

  {"s26": {"serial": "<adb serial>"}, "iphone18pro": {"udid": "<UDID>", "coredevice": "<devicectl identifier>"}}

merge(devices) fills each schedule entry's empty id fields from that file (a value written in the schedule itself, as in
a test's own schedule, is kept) and puts the entry's serial in place of {serial} in its `hold` and `hold_also_check`
paths. placeholders() maps each id of the file to the text a committed record carries instead: <serial> for an adb
serial, <device-id> for an Apple id; scripts/dashboard_post.py scrubs them before it commits the records.

  python3 scripts/device_ids.py scrub <file or dir>...   # the same replacement in text files, for a hand commit
"""
import json
import os
import sys

FIELDS = ("serial", "udid", "coredevice")


def path():
    return os.environ.get("EDGE_LLM_BENCH_DEVICE_IDS") or os.path.expanduser("~/.config/edge-llm-bench/device_ids.json")


def load():
    p = path()
    if not os.path.exists(p):
        return {}
    with open(p) as fh:
        return json.load(fh)


def merge(devices, ids=None):
    ids = load() if ids is None else ids
    for key, dev in devices.items():
        if not isinstance(dev, dict):
            continue
        for f in FIELDS:
            if not dev.get(f) and (ids.get(key) or {}).get(f):
                dev[f] = ids[key][f]
        serial = dev.get("serial")
        if serial:
            if isinstance(dev.get("hold"), str):
                dev["hold"] = dev["hold"].replace("{serial}", serial)
            if isinstance(dev.get("hold_also_check"), list):
                dev["hold_also_check"] = [p.replace("{serial}", serial) if isinstance(p, str) else p
                                          for p in dev["hold_also_check"]]
    return devices


def placeholders(ids=None):
    ids = load() if ids is None else ids
    out = {}
    for entry in ids.values():
        for f in FIELDS:
            v = (entry or {}).get(f)
            if isinstance(v, str) and len(v) >= 6:
                out[v] = "<serial>" if f == "serial" else "<device-id>"
    return out


def scrub_text(text, forms=None):
    forms = placeholders() if forms is None else forms
    n = 0
    for v in sorted(forms, key=len, reverse=True):
        k = text.count(v)
        if k:
            text = text.replace(v, forms[v])
            n += k
    return text, n


def main(argv):
    if len(argv) < 2 or argv[0] != "scrub":
        print(__doc__.strip(), file=sys.stderr)
        return 2
    forms = placeholders()
    if not forms:
        print(f"no device ids in {path()}: nothing to scrub", file=sys.stderr)
        return 2
    files = []
    for a in argv[1:]:
        if os.path.isdir(a):
            for r, ds, fs in os.walk(a):
                ds[:] = [d for d in ds if d != ".git"]
                files += [os.path.join(r, f) for f in fs]
        else:
            files.append(a)
    changed = 0
    for p in files:
        if os.path.islink(p) or not os.path.isfile(p):
            continue
        with open(p, "rb") as fh:
            data = fh.read()
        if b"\0" in data[:8192]:
            continue
        text = data.decode("utf-8", "surrogateescape")
        new, n = scrub_text(text, forms)
        if n:
            with open(p, "wb") as fh:
                fh.write(new.encode("utf-8", "surrogateescape"))
            changed += 1
            print(f"{p}: {n}")
    print(f"scrubbed {changed} files")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
