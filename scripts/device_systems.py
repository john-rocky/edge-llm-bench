#!/usr/bin/env python3
"""Write methodology/device-systems.tsv: which system stood on each measured device, from which day to which, as the stored records name it.

    device_systems.py TREE [TREE ...] > device-systems.tsv

Days are the records' own (UTC). A record that names less than its neighbours (an older Windows record without the update number, an iPhone record without the
build) joins the line it agrees with; the builds of the iPhones stand in session_provenance.txt. Lab phones are left out: every session there is another unit.
So are the sessions that do not count ("admitted": false in their SESSION.json)."""
import collections, glob, json, os, re, sys
import device_system  # the one reader of a build number: the column os_build of the summary comes from it too
from build_summary import session_rejected_of
PLATFORMS = {"macOS": "mac", "iOS": "ios", "iPadOS": "ios", "Android": "android", "Windows": "windows", "Linux": "linux"}      # systemName of a record
seen = collections.defaultdict(lambda: collections.defaultdict(set)); gpu = {}; partly = set(); sessions = {}
def parts(version):
    """("27.0", "26A428") from "Version 27.0 (Build 26A428)"."""
    m = re.fullmatch(r"(.*?)\s*\((?:Build )?([0-9A-Za-z]+)\)", version)
    return m.groups() if m else (version, "")
def names_less(one, other):
    """Does `other` say all that `one` says of version and build, and more?"""
    (v, b), (w, c) = one.split("|"), other.split("|")
    return w.startswith(v) and b in ("", c)
def short(text): return re.sub(r"^Version |^Microsoft Windows 11 Home ", "", str(text or ""))
for tree in sys.argv[1:]:
    raw = tree + "/results/raw"
    for p in glob.iglob(raw + "/**/host*.json", recursive=True):
        try: h = json.load(open(p, errors="replace"))
        except ValueError: continue
        if isinstance(h, dict) and isinstance(h.get("gpus"), list):
            gpu[os.path.relpath(p, raw).split(os.sep)[0]] = "; ".join(f"{g.get('name', '').split(' Laptop')[0]} {g.get('driverVersion')}" for g in h["gpus"]) + (f"; {h['npuDriver']}" if h.get("npuDriver") else "")
    for p in glob.iglob(raw + "/**/*.json*", recursive=True):
        text = open(p, errors="replace").read()
        if '"device"' not in text: continue
        for part in [text] if p.endswith(".json") else text.splitlines():
            try: r = json.loads(part)
            except ValueError: continue
            d = r.get("device") if isinstance(r, dict) else None
            if not isinstance(d, dict) or "ddp" in d or "ddp" in (r.get("conditions") or {}): continue
            name, day = str(d.get("modelIdentifier") or d.get("model") or d.get("name") or ""), str(r.get("timestamp") or "")[:10]
            platform = PLATFORMS.get(d.get("systemName"))
            if not re.fullmatch(r"20\d\d-\d\d-\d\d", day) or not name or not platform: continue
            c = os.path.relpath(p, raw).split(os.sep)[0]
            if "ddp" in c or session_rejected_of(p, sessions): continue
            version = f"{parts(short(d.get('systemVersion')))[0]}|{device_system.build_of(d, p)}"
            seen[name, platform][version, str(d.get("securityPatch") or d.get("security_patch") or ""), gpu.get(c, "") if platform == "windows" else ""].add((day, c))
print("platform\tdevice\tfirst_day\tlast_day\tos_version\tos_build\tsecurity_patch\tgpu_driver\tsource")
for (name, platform), systems in sorted(seen.items()):
    for key in list(systems):       # a line that names less joins the only fuller one of its name, if their days touch
        fuller = [k for k in systems if k[0] != key[0] and names_less(key[0], k[0]) and k[1:] == key[1:]]
        if len(fuller) == 1 and min(systems[key])[0] <= max(systems[fuller[0]])[0] and max(systems[key])[0] >= min(systems[fuller[0]])[0]:
            systems[fuller[0]] |= systems.pop(key); partly.add((name, fuller[0]))
    for (version, patch, driver), days in sorted(systems.items(), key=lambda x: min(x[1])):
        a, b = min(days), max(days); n = len({c for _, c in days})
        print(platform, name, a[0], b[0], *version.split("|"), patch, driver, f"{n} sets of runs, {a[1]} to {b[1]}" + ("; some records name the version only in part" if (name, (version, patch, driver)) in partly else ""), sep="\t")
