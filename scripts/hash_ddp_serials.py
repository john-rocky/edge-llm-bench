#!/usr/bin/env python3
"""No plain phone serial in a tracked file: what a record holds is its SHA-256 (serialSha256), for a lab
unit (device.ddp, conditions.ddp) as for an attached phone.

  python3 scripts/hash_ddp_serials.py --check   # exit 1 when a plain serial is left (CI)
  python3 scripts/hash_ddp_serials.py           # rewrite the tracked files in place

A plain serial is found as
  field  under results/, in a .json / .jsonl file: the key "serial" of an object under the key "ddp"
  line   under results/: "ro.serialno: <value>" (ro.boot.serialno and getprop's "[ro.serialno]: [<value>]" too),
         or "androidboot.serialno=<value>"
  token  anywhere, .gz files and file names included: 8 to 24 letters and digits (both), in any case, whose
         SHA-256, as written or in capitals, is a serialSha256 / serialnoSha256 of a tracked file, or is that
         of a field or line value
  udid   under results/: an iPhone's 00008XXX-XXXXXXXXXXXXXXXX
A value that is empty, starts with "<", holds a "$" or is already 64 hex digits is no serial.

The same files hold no name of the Cloud account either: under results/, in a ddp/, device-jsonl*/ or
app-path*/ folder,
"projects/" and "gs://" are followed by a placeholder ($PROJECT, $BUCKET), never by a plain name
(android/ddp/scrub.py nameless, which the drivers apply before they store a file). The output names files and
kinds, never a value (CI logs are public).

The rewrite renames the field to serialSha256 and the ro.serialno line to ro.serialnoSha256 and puts the hash
where the value stood; every other byte of the file stays.

git grep reads the tree (PCRE: a git built with it); Python reads only the files it names, and the .gz files.
"""
import argparse
import collections
import gzip
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "android", "ddp"))
from scrub import serial_sha256  # noqa: E402

PROP = rb"ro\.(?:boot\.)?serialno"
LINE = re.compile(rb"(?m)(" + PROP + rb")(:[ \t]*)([^\s\"'<>$\[\]]+)(?=[ \t\r]*$)")
GETPROP = re.compile(rb"\[(" + PROP + rb")\](:[ \t]*)\[([^\]\s<>$]+)\]")
BOOT = re.compile(rb"androidboot\.serialno=([A-Za-z0-9._:-]+)")
FIELD = re.compile(rb"\"serial\"([ \t\r\n]*:[ \t\r\n]*)\"([^\"\\]*)\"")
# the same pattern for git grep and for Python: a recorded hash, its 64 digits last
HASHED = r"""serial(?:no)?Sha256\]?["']?[ \t]*[:=][ \t]*["'\[]?[0-9a-f]{64}(?![0-9a-f])"""
TOKEN = re.compile(rb"(?<![A-Za-z0-9])[A-Za-z0-9]{8,24}(?![A-Za-z0-9])")
# TOKEN for git grep, with a letter and a digit asked for there, so it prints far fewer words
WORD = r"(?<![A-Za-z0-9])(?=[A-Za-z]{0,23}[0-9])(?=[0-9]{0,23}[A-Za-z])[A-Za-z0-9]{8,24}(?![A-Za-z0-9])"
UDID = re.compile(rb"(?<![A-Za-z0-9])0000[0-9]{4}-[0-9A-F]{16}(?![A-Za-z0-9])")
HEX64 = re.compile(r"[0-9a-f]{64}")
# a Cloud project's or bucket's name as the platform's documents write it; $PROJECT, $BUCKET and the other
# placeholders start with a sign, so the rule holds no name
CLOUD = re.compile(rb"(projects/|gs://)([A-Za-z0-9][A-Za-z0-9._:-]*)")
CLOUD_WORD = {b"projects/": b"$PROJECT", b"gs://": b"$BUCKET"}
CLOUD_FILES = (":(glob)results/**/ddp/**", ":(glob)results/**/device-jsonl*/**", ":(glob)results/**/app-path*/**")


def git_grep(root, *args, paths=()):
    """git grep's output over the tracked files of the checkout, whatever the user's grep.* settings."""
    cmd = ["git", "-C", root, "-c", "grep.lineNumber=false", "-c", "grep.column=false", "grep", "--no-color",
           "-a", *args, "--", *paths]
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode not in (0, 1):
        sys.exit(f"git grep failed (rc {r.returncode}): {r.stderr.decode('utf-8', 'replace')[:500]}")
    return r.stdout


def names(listed):
    return [p for p in listed.decode("utf-8", "surrogateescape").split("\0") if p]


def placeholder(value):
    return not value or value.startswith("<") or "$" in value or HEX64.fullmatch(value) is not None


def ddp_serials(node):
    """The "serial" values of every object under a "ddp" key."""
    if isinstance(node, dict):
        ddp = node.get("ddp")
        if isinstance(ddp, dict) and isinstance(ddp.get("serial"), str):
            yield ddp["serial"]
        for value in node.values():
            yield from ddp_serials(value)
    elif isinstance(node, list):
        for value in node:
            yield from ddp_serials(value)


def stored_values(path, data):
    """{(kind, value)} a results/ file holds as a field, a line or a UDID."""
    found = {("line", m.group(3).decode("utf-8", "replace")) for rx in (LINE, GETPROP) for m in rx.finditer(data)}
    found |= {("line", m.group(1).decode()) for m in BOOT.finditer(data)}
    if path.removesuffix(".gz").endswith((".json", ".jsonl")) and b'"serial"' in data:
        for chunk in (data.splitlines() if path.removesuffix(".gz").endswith(".jsonl") else [data]):
            try:
                found |= {("field", v) for v in ddp_serials(json.loads(chunk))}
            except ValueError:
                pass
    found |= {("udid", m.decode()) for m in UDID.findall(data)}
    return {(kind, v) for kind, v in found if not placeholder(v)}


def read(root, path):
    with open(os.path.join(root, path), "rb") as fh:
        data = fh.read()
    return gzip.decompress(data) if path.endswith(".gz") else data


def cloud_names(root):
    """{path: {"projects/<name>" or "gs://<name>"}}: the lab's documents and records that hold a plain name."""
    out = {}
    for path in names(git_grep(root, "-l", "-z", "-P", "(?:projects/|gs://)[A-Za-z0-9]", paths=CLOUD_FILES)):
        if os.path.isfile(os.path.join(root, path)):
            out[path] = {(a + b).decode() for a, b in CLOUD.findall(read(root, path))}
    return out


def nameless(data, found):
    """The file's bytes with each name it holds after projects/ or gs://, and the same name standing alone,
    replaced by $PROJECT or $BUCKET. found: the file's set of cloud_names."""
    pairs = [CLOUD.fullmatch(v.encode()).groups() for v in found]
    for prefix, name in sorted(pairs, key=lambda p: -len(p[1])):  # a bucket's name may hold the project's
        data = re.sub(re.escape(prefix + name) + rb"(?![A-Za-z0-9._:-])", lambda m: prefix + CLOUD_WORD[prefix], data)
    for prefix, name in sorted(pairs, key=lambda p: -len(p[1])):
        if len(name) >= 6:  # a project id has 6 characters or more; a shorter word standing alone may be anything
            data = re.sub(rb"(?<![A-Za-z0-9._-])" + re.escape(name) + rb"(?![A-Za-z0-9_-])",
                          lambda m: CLOUD_WORD[prefix], data)
    return data


def scan(root, paths):
    """-> ({path: {(kind, value)}}, the recorded hashes): every tracked file that holds a plain serial."""
    hits = collections.defaultdict(set)
    packed = {path: read(root, path) for path in paths if path.endswith(".gz")}
    recorded = {m[-64:].decode() for m in git_grep(root, "-h", "-o", "-P", HASHED).split()}
    recorded |= {m[-64:].decode() for data in packed.values() for m in re.findall(HASHED.encode(), data)}

    named = names(git_grep(root, "-l", "-z", "-P", '"serial"|serialno|0000[0-9]{4}-[0-9A-F]{16}', paths=("results",)))
    for path in set(named) | {p for p in packed if p.startswith("results/")}:
        if os.path.isfile(os.path.join(root, path)):
            hits[path] |= stored_values(path, packed.get(path) or read(root, path))
    known = recorded | {serial_sha256(f) for found in hits.values() for _, v in found for f in (v, v.upper())}

    def serials(words):
        out = set()
        for word in set(words):
            if not word.isdigit() and not word.isalpha():
                value = word.decode()
                if serial_sha256(value) in known or serial_sha256(value.upper()) in known:
                    out.add(value)
        return out

    in_text = serials(git_grep(root, "-h", "-o", "-P", WORD).split())
    if in_text:  # which files: only now, git grep's words come without their file
        any_of = "(?:" + "|".join(sorted(in_text)) + ")"
        for path in names(git_grep(root, "-l", "-z", "-P", any_of)):
            if os.path.isfile(os.path.join(root, path)) and not path.endswith(".gz"):
                words = {w.decode() for w in TOKEN.findall(read(root, path))}
                hits[path] |= {("token", v) for v in words & in_text}
    for path, data in packed.items():
        hits[path] |= {("token", v) for v in serials(TOKEN.findall(data))}
    in_names = serials(TOKEN.findall("\n".join(paths).encode("utf-8", "surrogateescape")))
    if in_names:
        for path in paths:
            words = {w.decode() for w in TOKEN.findall(path.encode("utf-8", "surrogateescape"))}
            hits[path] |= {("file name", v) for v in words & in_names}
    return {path: found for path, found in hits.items() if found}, recorded


def hashes_for(hits, recorded):
    """{value: the hash to put there}. A lower-case or mixed-case copy of a unit gets the unit's hash."""
    stored = {v for found in hits.values() for kind, v in found if kind in ("field", "line")}
    out = {}
    for value in {v for found in hits.values() for _, v in found}:
        upper = value.upper()
        as_upper = (upper != value and serial_sha256(value) not in recorded
                    and (serial_sha256(upper) in recorded or upper in stored))
        out[value.encode()] = serial_sha256(upper if as_upper else value).encode()
    return out


def rewrite(data, table):
    """The file's bytes with each of its plain serials (the keys of table) hashed; nothing else changes."""
    def field(m):
        if m.group(2) not in table:
            return m.group(0)
        return b'"serialSha256"' + m.group(1) + b'"' + table[m.group(2)] + b'"'

    def line(m):
        if m.group(3) not in table:
            return m.group(0)
        return m.group(1) + b"Sha256" + m.group(2) + table[m.group(3)]

    def getprop(m):
        if m.group(3) not in table:
            return m.group(0)
        return b"[" + m.group(1) + b"Sha256]" + m.group(2) + b"[" + table[m.group(3)] + b"]"

    data = GETPROP.sub(getprop, LINE.sub(line, FIELD.sub(field, data)))
    for value in sorted(table, key=len, reverse=True):
        data = re.sub(rb"(?<![A-Za-z0-9])" + re.escape(value) + rb"(?![A-Za-z0-9])", table[value], data)
    return data


def shown(path, found):
    for _, value in found:
        path = path.replace(value, "<serial>")
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true",
                    help="write nothing; exit 1 when a plain serial, or a project or bucket name, is left")
    ap.add_argument("--root", default=ROOT, help="the git checkout to read (default: this one)")
    args = ap.parse_args(argv)
    paths = [p for p in names(subprocess.check_output(["git", "-C", args.root, "ls-files", "-z"]))
             if os.path.isfile(os.path.join(args.root, p)) and not os.path.islink(os.path.join(args.root, p))]
    hits, recorded = scan(args.root, paths)
    values = {v for found in hits.values() for _, v in found}
    kinds = collections.Counter(kind for found in hits.values() for kind, _ in found)
    print(f"{len(paths)} tracked files: {len(hits)} with a plain serial, {len(values)} distinct values"
          + "".join(f"; {kind}: {n} file-values" for kind, n in sorted(kinds.items())))
    cloud = cloud_names(args.root)
    print(f"{len(cloud)} files with a plain project or bucket name")
    if args.check:
        wrong = {path: {k for k, _ in hits.get(path, ())} | ({"cloud name"} if path in cloud else set())
                 for path in set(hits) | set(cloud)}
        for path in sorted(wrong)[:20]:
            print(f"  {shown(path, hits.get(path, ()))}: {', '.join(sorted(wrong[path]))}")
        if len(wrong) > 20:
            print(f"  ... and {len(wrong) - 20} more")
        if wrong:
            print("to hash or replace them: python3 scripts/hash_ddp_serials.py")
        return 1 if wrong else 0
    table = hashes_for(hits, recorded)
    left = []
    written = 0
    for path in sorted(set(hits) | set(cloud)):
        found = hits.get(path, set())
        if any(kind == "file name" for kind, _ in found) or path.endswith(".gz"):
            left.append(shown(path, found))
            continue
        mine = {v.encode(): table[v.encode()] for _, v in found}
        data = read(args.root, path)
        new = rewrite(data, mine) if mine else data
        if path in cloud:
            new = nameless(new, cloud[path])
        if new != data:
            with open(os.path.join(args.root, path), "wb") as fh:
                fh.write(new)
            written += 1
    print(f"{written} files rewritten")
    for path in left:
        print(f"  by hand (file name or .gz): {path}")
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main())
