#!/usr/bin/env python3
"""Replaces the Windows account name in a campaign's logs and records: C:\\Users\\<name> becomes C:\\Users\\USER.

  python3 scripts/hide_windows_account.py results/raw/<campaign> [...]          rewrites the files in place
  python3 scripts/hide_windows_account.py --check results/raw/<campaign> [...]  changes nothing, exit 1 if a name is there

scripts/windows_ssh_executor.py runs clean_folder on the logs it copies from the host before they reach results/raw, so
the records, which are made from those logs, never hold the name. The command is for a folder written another way.

The name is read from the files themselves: the folder after Users in a path that starts at a drive, spelled with single
or doubled backslashes (JSON, and JSON inside JSON), with forward slashes, or as /mnt/c/Users (WSL), /c/Users (MSYS) or
c$ (a share). Every path of that profile folder is then changed, the ones without a drive too, whatever their case, and
each keeps its own spelling. Files are read as bytes, so nothing else in them changes. The name outside such a path is
left as it is and reported (exit 1): it may be an ordinary word.
"""

import argparse
import json
import os
import pathlib
import re
import sys
import tempfile

HIDDEN = b"USER"
# Windows' own folders under Users, and the replacement itself
NOT_ACCOUNTS = {b"user", b"public", b"default", b"default user", b"all users"}
SLASHES = rb"[\\/]{1,8}"
DRIVE = rb"(?:\b[a-z][:$]|(?:/mnt|/cygdrive)?/[a-z])"
NOT_IN_A_NAME = rb"\\/:*?\"<>|\x00-\x1f"
ESCAPED = rb"\\u[0-9a-f]{4}"  # how a JSON string holds a letter beyond ASCII
# <drive>\Users\<name>, up to the next slash (a name may hold blanks), or a name without blanks at the path's end
NAMED = re.compile(
    rb"(?i)" + DRIVE + SLASHES + rb"users(?!(?:\\\\)+" + ESCAPED + rb")" + SLASHES
    + rb"(?:([^" + NOT_IN_A_NAME + rb"%](?:[^" + NOT_IN_A_NAME + rb"]{0,62}[^" + NOT_IN_A_NAME + rb" ])?)(?=[\\/])"
    + rb"|([^" + NOT_IN_A_NAME + rb"%\s][^" + NOT_IN_A_NAME + rb"\s',;)\]]{0,63}))")
# the same in a JSON string, for a name that starts with a letter beyond ASCII
NAMED_ESCAPED = re.compile(
    rb"(?i)" + DRIVE + rb"\\\\users\\\\(" + ESCAPED + rb"(?:" + ESCAPED + rb"|[^" + NOT_IN_A_NAME + rb"]){0,63})(?=\\\\|\")")


def account_names(data: bytes) -> set:
    """The account names the paths in data name, in lower case."""
    sure, at_an_end = set(), set()
    for before_a_slash, plain in NAMED.findall(data):
        (sure if before_a_slash else at_an_end).add((before_a_slash or plain.rstrip(b".")).lower())
    sure |= {json.loads(b'"' + name + b'"').lower().encode("utf-8") for name in NAMED_ESCAPED.findall(data)}
    # C:\Users\Jane Doe at a path's end reads as Jane: the name another path shows whole is the account
    names = sure | {n for n in at_an_end if not any(m.startswith(n + b" ") for m in sure)}
    return names - NOT_ACCOUNTS - {b""}


def spellings(name: bytes) -> list:
    """The name as a log holds it and, when that differs, as a JSON string does."""
    text = name.decode("utf-8", errors="replace")
    return list(dict.fromkeys([name, json.dumps(text)[1:-1].encode("ascii")]))


def any_of(names: set) -> bytes:
    return b"|".join(re.escape(s) for name in sorted(names, key=len, reverse=True) for s in spellings(name))


def hide(data: bytes, names: set) -> tuple:
    """data with every profile path of names changed -> (the new bytes, how many paths changed)."""
    if not names:
        return data, 0
    path = re.compile(rb"(?i)([\\/]users" + SLASHES + rb")(?:" + any_of(names) + rb")(?![\w-])")
    return path.subn(lambda m: m.group(1) + HIDDEN, data)


def left_over(data: bytes, names: set) -> int:
    """How often a name still stands in data as a word of its own."""
    return len(re.findall(rb"(?i)(?<![\w-])(?:" + any_of(names) + rb")(?![\w-])", data)) if names else 0


def files_of(folder: pathlib.Path) -> list:
    return sorted(p for p in folder.rglob("*") if p.is_file() and not p.is_symlink())


def clean_folder(folder: pathlib.Path, check: bool = False) -> tuple:
    """Changes every file under folder in place -> (files changed, paths changed, [(file, how often a name is left)]).
    check=True only counts. A file that needs no change is not written."""
    files = files_of(folder)
    names = set()
    for path in files:
        names |= account_names(path.read_bytes())
    changed = paths = 0
    left = []
    for path in files:
        data = path.read_bytes()
        new, n = hide(data, names)
        if n:
            changed, paths = changed + 1, paths + n
            if not check:
                fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".hide-")
                with os.fdopen(fd, "wb") as fh:
                    fh.write(new)
                os.chmod(tmp, path.stat().st_mode & 0o777)
                os.replace(tmp, path)
        rest = left_over(new, names)
        if rest:
            left.append((path, rest))
    return changed, paths, left


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("folders", nargs="+", type=pathlib.Path, help="campaign folders")
    ap.add_argument("--check", action="store_true", help="change nothing; exit 1 when an account name is there")
    args = ap.parse_args(argv)
    for folder in args.folders:
        if not folder.is_dir():
            ap.error(f"{folder}: no such folder")
    bad = False
    for folder in args.folders:
        changed, paths, left = clean_folder(folder, args.check)
        print(f"{folder}: {paths} path(s) in {changed} file(s) {'name' if args.check else 'named'} the account"
              + ("" if args.check else ", now USER"))
        for path, n in left:
            print(f"  {path}: the name stands {n} time(s) outside a path of its folder, not changed", file=sys.stderr)
        bad |= bool(left) or (args.check and bool(paths))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
