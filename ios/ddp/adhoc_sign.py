#!/usr/bin/env python3
"""Ad-hoc code signature of an iOS app bundle, on any host with python3 (no Xcode, no key, no other tool).

  python3 ios/ddp/adhoc_sign.py <App.app>        # signs the bundle in place, nested code first

Developer Device Platform signs an app again with its own profile before it installs it, but it refuses an app
that carries no signature at all (IOS_APP_SIGNING_ERROR; read on 2026-12-23). The published apps carry none. An
ad-hoc signature names no signer: it is the list of hashes that `codesign --sign -` writes, and it is enough for the
lab. An iPhone does not accept it; to run the app on your own phone, sign it with your own identity.

What is written, for each bundle from the inside out: `_CodeSignature/CodeResources` (the SHA-1 and SHA-256 of every
file), and in the Mach-O file a code directory with SHA-256 page hashes, an empty requirement set and an empty CMS
blob. 64-bit Mach-O files are taken, thin or universal; anything else is refused.
"""
import hashlib
import os
import plistlib
import re
import struct
import sys

MH_MAGIC_64 = 0xFEEDFACF
FAT_MAGIC = 0xCAFEBABE
MH_EXECUTE = 2
LC_SEGMENT_64 = 0x19
LC_CODE_SIGNATURE = 0x1D
PAGE = 4096
CODE_FOLDERS = ("Frameworks", "PlugIns")       # where an iOS app keeps code of its own
CS_ADHOC = 0x2
CS_EXECSEG_MAIN_BINARY = 0x1

RULES = {
    "^.*": True,
    "^.*\\.lproj/": {"optional": True, "weight": 1000.0},
    "^.*\\.lproj/locversion.plist$": {"omit": True, "weight": 1100.0},
    "^Base\\.lproj/": {"weight": 1010.0},
    "^version.plist$": True,
}
RULES2 = {
    ".*\\.dSYM($|/)": {"weight": 11.0},
    "^(.*/)?\\.DS_Store$": {"omit": True, "weight": 2000.0},
    "^.*": True,
    "^.*\\.lproj/": {"optional": True, "weight": 1000.0},
    "^.*\\.lproj/locversion.plist$": {"omit": True, "weight": 1100.0},
    "^Base\\.lproj/": {"weight": 1010.0},
    "^Info\\.plist$": {"omit": True, "weight": 20.0},
    "^PkgInfo$": {"omit": True, "weight": 20.0},
    "^embedded\\.provisionprofile$": {"weight": 20.0},
    "^version\\.plist$": {"weight": 20.0},
}


class SignError(Exception):
    """The file is not one this module can sign; the message names it."""


def _blob(magic, body):
    return struct.pack(">II", magic, 8 + len(body)) + body


REQUIREMENTS = _blob(0xFADE0C01, struct.pack(">I", 0))
CMS = _blob(0xFADE0B01, b"")


def _align(n, to):
    return (n + to - 1) // to * to


def _code_directory(identifier, code, limit, special, exec_seg):
    """The code directory over `code[:limit]`; `special` is {slot number: digest}."""
    ident = identifier.encode() + b"\0"
    slots = max(special) if special else 0
    pages = (limit + PAGE - 1) // PAGE
    header = 88
    hash_offset = header + len(ident) + slots * 32
    length = hash_offset + pages * 32
    out = struct.pack(">IIIIIIIIIBBBBI", 0xFADE0C02, length, 0x20400, CS_ADHOC, hash_offset, header,
                      slots, pages, limit, 32, 2, 0, 12, 0)
    out += struct.pack(">IIIQ", 0, 0, 0, 0)                   # no scatter, no team, spare, 64-bit limit unused
    out += struct.pack(">QQQ", *exec_seg)
    assert len(out) == header
    out += ident
    for slot in range(slots, 0, -1):
        out += special.get(slot, bytes(32))
    view = memoryview(code)
    for page in range(pages):
        out += hashlib.sha256(view[page * PAGE:min((page + 1) * PAGE, limit)]).digest()
    return out


def _super_blob(directory):
    parts = [(0, directory), (2, REQUIREMENTS), (0x10000, CMS)]
    offset = 12 + 8 * len(parts)
    index = b""
    for slot, blob in parts:
        index += struct.pack(">II", slot, offset)
        offset += len(blob)
    return struct.pack(">III", 0xFADE0CC0, offset, len(parts)) + index + b"".join(b for _, b in parts)


def is_macho(path):
    """Whether the file starts as a Mach-O or a universal file does."""
    with open(path, "rb") as fh:
        head = fh.read(4)
    return head in (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf")


def _sign_slice(path, data, identifier, info_plist, resources):
    """One thin Mach-O file as a bytearray -> the same with the ad-hoc signature in the place of an earlier one."""
    if len(data) < 32 or struct.unpack_from("<I", data)[0] != MH_MAGIC_64:
        raise SignError(f"{path}: not a 64-bit Mach-O file")
    file_type, ncmds, size_cmds = struct.unpack_from("<III", data, 12)
    at, text, linkedit, signature, first_section = 32, None, None, None, len(data)
    for _ in range(ncmds):
        cmd, size = struct.unpack_from("<II", data, at)
        if size < 8 or at + size > 32 + size_cmds:
            raise SignError(f"{path}: broken load commands")
        if cmd == LC_SEGMENT_64:
            name = bytes(data[at + 8:at + 24]).rstrip(b"\0")
            _, _, file_off, file_size = struct.unpack_from("<QQQQ", data, at + 24)
            sections = struct.unpack_from("<I", data, at + 64)[0]
            for k in range(sections):
                offset = struct.unpack_from("<I", data, at + 72 + 80 * k + 48)[0]
                if offset:
                    first_section = min(first_section, offset)
            if name == b"__TEXT":
                text = (file_off, file_size)
            elif name == b"__LINKEDIT":
                linkedit = (at, file_off, file_size)
        elif cmd == LC_CODE_SIGNATURE:
            signature = at
        at += size
    if not text or not linkedit:
        raise SignError(f"{path}: no __TEXT or no __LINKEDIT segment")
    if linkedit[1] + linkedit[2] != len(data):
        raise SignError(f"{path}: data after the __LINKEDIT segment")
    if signature is None:
        if at + 16 > first_section or any(data[at:at + 16]):
            raise SignError(f"{path}: no room for one more load command")
        signature, limit = at, _align(len(data), 16)
        struct.pack_into("<II", data, 16, ncmds + 1, size_cmds + 16)
        data += bytes(limit - len(data))
    else:
        limit, old = struct.unpack_from("<II", data, signature + 8)
        if limit + old != len(data) or limit % 16:
            raise SignError(f"{path}: the earlier signature is not the last thing in the file")
        del data[limit:]
    special = {2: hashlib.sha256(REQUIREMENTS).digest()}
    if info_plist is not None:
        special[1] = hashlib.sha256(info_plist).digest()
    if resources is not None:
        special[3] = hashlib.sha256(resources).digest()
    exec_seg = (text[0], text[1], CS_EXECSEG_MAIN_BINARY if file_type == MH_EXECUTE else 0)
    size = _align(len(_super_blob(_code_directory(identifier, bytes(limit), limit, special, exec_seg))), 16)
    struct.pack_into("<IIII", data, signature, LC_CODE_SIGNATURE, 16, limit, size)
    segment = limit + size - linkedit[1]
    struct.pack_into("<Q", data, linkedit[0] + 48, segment)                       # the segment's file size
    struct.pack_into("<Q", data, linkedit[0] + 32, _align(segment, 16384))        # and its size in memory
    blob = _super_blob(_code_directory(identifier, data, limit, special, exec_seg))
    return data + blob + bytes(size - len(blob))


def sign_macho(path, identifier, info_plist=None, resources=None):
    """Writes the ad-hoc signature into the Mach-O file at `path`; a universal file gets one for each slice."""
    with open(path, "rb") as fh:
        data = fh.read()
    if data[:4] == struct.pack(">I", FAT_MAGIC) and len(data) > 8:
        slices, at = [], 8
        for _ in range(struct.unpack_from(">I", data, 4)[0]):
            kind, sub, offset, size, align = struct.unpack_from(">IIIII", data, at)
            slices.append((kind, sub, align,
                           _sign_slice(path, bytearray(data[offset:offset + size]), identifier, info_plist, resources)))
            at += 20
        header, body, offset = struct.pack(">II", FAT_MAGIC, len(slices)), bytearray(), 8 + 20 * len(slices)
        for kind, sub, align, part in slices:
            start = _align(offset + len(body), 1 << align)
            body += bytes(start - offset - len(body)) + part
            header += struct.pack(">IIIII", kind, sub, start, len(part), align)
        data = header + body
    else:
        data = _sign_slice(path, bytearray(data), identifier, info_plist, resources)
    mode = os.stat(path).st_mode
    with open(path + ".signing", "wb") as fh:
        fh.write(data)
    os.chmod(path + ".signing", mode)
    os.replace(path + ".signing", path)


def _rule(rules, name):
    """The weightiest rule that takes this file, or None when it is left out of the list."""
    best, found = -1.0, None
    for pattern, value in rules.items():
        weight = value.get("weight", 1.0) if isinstance(value, dict) else 1.0
        if weight > best and re.search(pattern, name):
            best, found = weight, value
    return None if found is None or (isinstance(found, dict) and found.get("omit")) else found


def _files(bundle):
    out = []
    for folder, dirs, names in os.walk(bundle):
        dirs.sort()
        for name in names:
            path = os.path.join(folder, name)
            rel = os.path.relpath(path, bundle).replace(os.sep, "/")
            if os.path.islink(path):
                raise SignError(f"{path}: a link inside the bundle; an iOS app has none")
            out.append((rel, path))
        for name in dirs:
            if os.path.islink(os.path.join(folder, name)):
                raise SignError(f"{os.path.join(folder, name)}: a link inside the bundle; an iOS app has none")
    return sorted(out)


def code_resources(bundle, executable=None):
    """The bytes of `_CodeSignature/CodeResources`: every file but the bundle's own executable and seal."""
    first, second = {}, {}
    for rel, path in _files(bundle):
        if rel == executable or rel.startswith("_CodeSignature/"):
            continue
        with open(path, "rb") as fh:
            body = fh.read()
        for rules, out, value in ((RULES, first, hashlib.sha1(body).digest()),
                                  (RULES2, second, {"hash2": hashlib.sha256(body).digest()})):
            rule = _rule(rules, rel)
            if rule is None:
                continue
            if isinstance(rule, dict) and rule.get("optional"):
                value = dict(value if isinstance(value, dict) else {"hash": value}, optional=True)
            out[rel] = value
    return plistlib.dumps({"files": first, "files2": second, "rules": RULES, "rules2": RULES2})


def sign_bundle(bundle):
    """Signs a bundle in place: the code inside it first, then the bundle itself. -> its identifier."""
    with open(os.path.join(bundle, "Info.plist"), "rb") as fh:
        plist = fh.read()
    info = plistlib.loads(plist)
    identifier, executable = info.get("CFBundleIdentifier"), info.get("CFBundleExecutable")
    if not identifier or not executable:
        raise SignError(f"{bundle}: Info.plist has no CFBundleIdentifier or no CFBundleExecutable")
    for folder in CODE_FOLDERS:
        base = os.path.join(bundle, folder)
        for name in sorted(os.listdir(base)) if os.path.isdir(base) else ():
            inner = os.path.join(base, name)
            if os.path.isdir(inner) and os.path.isfile(os.path.join(inner, "Info.plist")):
                sign_bundle(inner)
            elif os.path.isfile(inner) and is_macho(inner):
                sign_macho(inner, os.path.splitext(name)[0])
    resources = code_resources(bundle, executable)
    seal = os.path.join(bundle, "_CodeSignature")
    os.makedirs(seal, exist_ok=True)
    with open(os.path.join(seal, "CodeResources"), "wb") as fh:
        fh.write(resources)
    sign_macho(os.path.join(bundle, executable), identifier, plist, resources)
    return identifier


def main(argv):
    if len(argv) != 2 or argv[1].startswith("-"):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    try:
        print(f"signed {argv[1]} ({sign_bundle(argv[1].rstrip('/'))}, ad hoc)")
    except (SignError, OSError, plistlib.InvalidFileException) as exc:
        print(f"adhoc_sign.py: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
