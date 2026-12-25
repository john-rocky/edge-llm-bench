#!/usr/bin/env python3
"""One question for every reader of model files: is the file this row measures on this computer, and is it the one we
measure?

find(repo, name) answers it from the content, whatever snapshot of the Hub cache holds it, and not from the cache's
`refs/main`: a download of any other file of the same repo moves that to a snapshot folder that lacks the first file.
models/measured-files.json records the sha256, size, effective date and source commit of each pinned file. A file
replaced on the Hub under the same name keeps its existing pin. A row that names a commit means
the content at that commit: the same bytes under another commit are the same file. For a file no entry names,
`refs/main` still says which one it is.

Nothing here writes, downloads or asks the Hub. Standard library only.

    python3 scripts/measured_files.py find ORG/REPO FILE
    python3 scripts/measured_files.py sections FILE.litertlm
"""
import argparse
import collections
import fnmatch
import hashlib
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# BENCH_MEASURED_FILES names another record: the tests' made-up files, or a trial of a new file beside the measured one
RECORD = os.environ.get("BENCH_MEASURED_FILES") or os.path.join(ROOT, "models", "measured-files.json")
TRACKED = os.path.join(ROOT, "models", "tracked-models.json")    # the files followed over time, each with its commit
RECIPES = os.path.join(ROOT, "models", "ortgenai-recipes.json")  # the ONNX folders, every file of them, by commit

HERE = "here"                         # the measured content is on this computer, whole
UNREAD = "here, its hash not read"    # a whole copy of the right size whose name in the cache does not tell its sha256
OTHER = "another version"             # this computer has the file, with other bytes than the measured ones
CUT = "cut short"                     # the measured content, not all of it: a download that was stopped
AWAY = "on a disk that is not mounted"
ABSENT = "not here"

# path: the copy to use (HERE and UNREAD, else None). sha256: that copy's, None when it is not known without reading it.
# want: the entry of the record (or what the caller asked for), None = no record names this file. why: a sentence for a
# log, empty when there is nothing to say. link: the cache entry that was looked at, usable or not.
Found = collections.namedtuple("Found", "state path sha256 want why link")

# where disks are mounted, and how a mounted one is told from the empty folder an unmounted one can leave behind
VOLUMES = "/Volumes"
is_mounted = os.path.ismount

SMALL = 64 << 20   # a file up to this size is read to learn its sha256

# The header of a .litertlm holds the time it was written and a random id, so one model written twice makes two files by their
# sha256. What the engine loads is in the sections: files with the same sections are one model here.
# {sha256 of the file written again: sha256 of the measured one}; `sections FILE` prints what to compare.
SAME_SECTIONS = {
    # Qwen3-0.6B_qualcomm_sm8850_p1024_ekv2048_chatcal.litertlm, its five sections: docs/dashboard-cells-v1.md
    "89b441f8526cae115a3df25929ccb29bd290229160554e116ff5347411adc7f0":
        "868a11d5cf85629305a8e310e5acbd1bf8024d7a8c963770e97cfbf442cca246",
}


def hub_dir():
    """The Hub cache of this process, by the same variables as the Hub's own library."""
    home = os.environ.get("HF_HOME") or os.path.join(os.environ.get("XDG_CACHE_HOME") or "~/.cache", "huggingface")
    return os.path.expanduser(os.environ.get("HF_HUB_CACHE") or os.environ.get("HUGGINGFACE_HUB_CACHE")
                              or os.path.join(home, "hub"))


def repo_dir(repo, hub=None):
    return os.path.join(hub or hub_dir(), "models--" + repo.replace("/", "--"))


def is_sha256(text):
    return isinstance(text, str) and re.fullmatch(r"[0-9a-f]{64}", text) is not None


def model_sha256(sha):
    """The sha256 by which two model files are compared: the measured file's for one with the same sections, else its own."""
    return SAME_SECTIONS.get(sha, sha)


def sections(path):
    """[(name, bytes, sha256)] of a .litertlm, in the order of the file: everything in it but the header and the padding."""
    import model_bits
    with model_bits.local_files([path]) as (src,):
        out = []
        for s in model_bits.litertlm_sections(src):
            digest = hashlib.sha256()
            for pos in range(s["begin"], s["end"], 1 << 22):
                digest.update(src.read(pos, min(1 << 22, s["end"] - pos)))
            out.append((s["items"].get("model_type") or f"kind {s['kind']}", s["end"] - s["begin"], digest.hexdigest()))
    return out


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 22), b""):
            digest.update(block)
    return digest.hexdigest()


def blob_sha256(path):
    """The sha256 the Hub cache names a file by, None when no name on the way to its bytes tells it.

    A repo's own blob (models--*/blobs/<sha256>) is named by the file's sha256; a small text file's by its git sha1. The
    Hub library since 2.x can keep the bytes in a store all repos share (blobs/<2 hex>/<name>): the repo's blob is then a
    link to a file named by another hash that looks just like a sha256 (read 2026-12-23: the blob 9fddc5a0… of a
    model.onnx, its registered sha256, leads to blobs/70/706cc2b7…). So the first name in a blobs folder counts, and
    never the name of the file the links end at."""
    for _ in range(40):
        folder, name = os.path.split(os.path.abspath(path))
        if os.path.basename(folder) == "blobs" and is_sha256(name):
            return name
        if not os.path.islink(path):
            return None
        path = os.path.join(os.path.realpath(folder), os.readlink(path))
    return None


# ---------------------------------------------------------------- the record

_RECORDS = {}
_COMMITS = {}   # (the three files) -> (their times, {(repo, file, commit): entry})


def load_record(path=None):
    """{(repo, file): entry} of models/measured-files.json; {} when there is none. Of several entries for one file the
    one with the latest `since` counts: the earlier ones say what was measured before."""
    path = path or RECORD
    try:
        stamp = os.stat(path).st_mtime_ns
    except OSError:
        return {}
    if _RECORDS.get(path, (None,))[0] != stamp:
        with open(path, encoding="utf-8") as fh:
            entries = json.load(fh)["files"]
        newest = {}
        for entry in sorted(entries, key=lambda e: e["since"]):
            newest[entry["repo"], entry["file"]] = entry
        _RECORDS[path] = (stamp, newest)
    return _RECORDS[path][1]


def content_at(repo, name, revision):
    """The content of a file at a commit as our own lists have it (the record, the tracked files, the ONNX recipes) ->
    an entry with sha256 and bytes, None when none of them names that commit of it. `name` None: an MLX folder, whose
    sha256 is model_bits.content_key of its files."""
    return _by_commit().get((repo, name, revision))


def names_at(repo, revision):
    """{name: entry} of every file of a repo whose content at a commit our own lists have."""
    return {name: entry for (r, name, commit), entry in _by_commit().items() if (r, commit) == (repo, revision) and name}


def _by_commit():
    stamps = tuple(os.stat(path).st_mtime_ns if os.path.exists(path) else None for path in (RECORD, TRACKED, RECIPES))
    key = (RECORD, TRACKED, RECIPES)
    if _COMMITS.get(key, (None,))[0] != stamps:
        known = {}

        def walk(node):
            if isinstance(node, dict):
                if node.get("repo") and node.get("revision") and is_sha256(node.get("sha256")):
                    known[node["repo"], node.get("file") or None, node["revision"]] = {   # "": a folder
                        k: node.get(k) for k in ("repo", "file", "revision", "sha256", "bytes")}
                node = list(node.values())
            if isinstance(node, list):
                for item in node:
                    walk(item)

        docs = {}
        for path in key:
            if os.path.exists(path):
                with open(path, encoding="utf-8") as fh:
                    docs[path] = json.load(fh)
        for recipe in (docs.get(RECIPES) or {}).get("recipes", []):
            for file, about in (recipe.get("files") or {}).items():
                walk({"repo": recipe.get("model_id"), "file": f"{recipe.get('folder')}/{file}",
                      "revision": recipe.get("revision"), **about})
        walk(docs.get(TRACKED))
        walk(docs.get(RECORD))
        _COMMITS[key] = (stamps, known)
    return _COMMITS[key][1]


def recorded(repo, name):
    """The entry of the record for this file of this repo, None when no entry names it."""
    return load_record().get((repo, name))


# ---------------------------------------------------------------- the lookup

def snapshots(repo, hub=None):
    """The repo's snapshot folders in the cache, by name."""
    top = os.path.join(repo_dir(repo, hub), "snapshots")
    try:
        return [os.path.join(top, name) for name in sorted(os.listdir(top)) if os.path.isdir(os.path.join(top, name))]
    except OSError:
        return []


def names(repo, hub=None):
    """Every file name some snapshot of the repo holds here, broken links included."""
    found = set()
    for top in snapshots(repo, hub):
        for folder, _dirs, files in os.walk(top):
            found.update(os.path.relpath(os.path.join(folder, f), top).replace(os.sep, "/") for f in files)
    return sorted(found)


def matching(repo, patterns, hub=None):
    """names() that match one of the patterns; all of them when patterns is None."""
    return [n for n in names(repo, hub) if patterns is None or any(fnmatch.fnmatchcase(n, p) for p in patterns)]


def main_snapshot(repo, hub=None):
    """The snapshot folder the cache's own refs/main names, None when it has none (a repo downloaded by commit)."""
    top = repo_dir(repo, hub)
    try:
        with open(os.path.join(top, "refs", "main"), encoding="utf-8") as fh:
            commit = fh.read().strip()
    except OSError:
        return None
    return os.path.join(top, "snapshots", commit) if commit else None


def holds(folder, name, want):
    """Whether a snapshot folder has the content of an entry (`want`), whole."""
    path = os.path.join(folder, name)
    have = size_of(path)
    if have is None or want.get("bytes") not in (None, have):
        return False
    return (blob_sha256(path) or (sha256_of(path) if have <= SMALL else None)) == want["sha256"]


def entries(repo, name, hub=None):
    """The snapshots' entries of this name, broken links too, the one made last first."""
    out = []
    for top in snapshots(repo, hub):
        path = os.path.join(top, name)
        if os.path.lexists(path):
            out.append((os.lstat(path).st_mtime_ns, path))
    return [path for _, path in sorted(out, reverse=True)]


def missing_volume(path):
    """The disk a link leads to when that disk is not mounted, else None."""
    real = os.path.realpath(path)
    if real.startswith(VOLUMES + os.sep):
        volume = os.path.join(VOLUMES, real[len(VOLUMES) + 1:].split(os.sep)[0])
        if not is_mounted(volume):
            return volume
    return None


def size_of(path):
    """The bytes behind a path, None when it leads to no file."""
    try:
        if os.path.realpath(path).endswith(".incomplete"):
            return None
        return os.path.getsize(path) if os.path.isfile(path) else None
    except OSError:
        return None


def hub_name(name, revision=None):
    """What the Hub calls the file a row names. A row beside a newer file of the same name calls the older one
    NAME_at-<the first 7 digits of its commit>.litertlm and says revision=<that commit>, so that the two have two names on a
    phone and in the records."""
    m = re.fullmatch(r"(.+)_at-([0-9a-f]{7})(\.\w+)", name or "")
    return m[1] + m[3] if m and (revision or "").startswith(m[2]) else name


def find(repo, name, revision=None, sha256=None, size=None, hub=None, read_bytes=True):
    """Where this computer has the file `name` of `repo` that is measured -> Found.

    With read_bytes=False the caller checks unnamed copies later, outside timing runs.
    Which content that is, first that applies: `sha256` (and `size`) of the caller; the content at `revision` (a commit,
    for a row that names one), under whatever commit it is here, or that commit's own snapshot when no list of ours has
    its content; the record's entry; with none of them, the snapshot the cache's own refs/main names (_unrecorded)."""
    name = hub_name(name, revision)
    want = {"repo": repo, "file": name, "sha256": sha256, "bytes": size} if sha256 else \
        content_at(repo, name, revision) if revision else recorded(repo, name)
    if want is None:
        return _unrecorded(repo, name, revision, hub)
    listed = entries(repo, name, hub=hub)
    if revision:   # its own snapshot before another one with the same bytes
        own = os.path.join(repo_dir(repo, hub), "snapshots", revision, name)
        listed.sort(key=lambda path: path != own)
    blob = os.path.join(repo_dir(repo, hub), "blobs", want["sha256"])
    named = {path: blob_sha256(path) for path in listed}
    same = [path for path in listed if named[path] == want["sha256"]]
    if os.path.lexists(blob):
        same.append(blob)   # last: a snapshot's entry carries the file's own name
    unnamed = [path for path in listed if named[path] is None]
    about = None
    for path in same:
        have = size_of(path)
        if have is not None and want.get("bytes") in (None, have):
            return Found(HERE, path, want["sha256"], want, "", path)
        about = about or (path, have)
    for path in unnamed:
        have = size_of(path)
        if have is None or want.get("bytes") not in (None, have):
            continue
        if not read_bytes or have > SMALL:
            return Found(UNREAD, path, None, want, "its name in the cache does not tell its sha256", path)
        if sha256_of(path) == want["sha256"]:
            return Found(HERE, path, want["sha256"], want, "", path)
    if about and about[1] is not None:
        return Found(CUT, None, None, want, f"cut short here: {about[1]:,} of {want['bytes']:,} bytes", about[0])
    if about is None and any(size_of(path) is not None for path in listed):
        path = next(p for p in listed if size_of(p) is not None)
        have = f"sha256 {named[path][:8]}…" if named[path] else "a sha256 its name does not tell"
        return Found(OTHER, None, None, want, f"another version is here ({have}, {size_of(path):,} bytes); measured is "
                                              f"{describe(want)}", path)
    return _gone([about[0]] if about else listed, want, repo_dir(repo, hub))


def _unrecorded(repo, name, revision, hub):
    """find() when nothing says which content is measured: the file of the row's commit, or of the snapshot the cache's own
    refs/main names, the answer the Hub's library gives without a network. No other version ever stands in for it; `why`
    tells of the others."""
    top = os.path.join(repo_dir(repo, hub), "snapshots", revision) if revision else main_snapshot(repo, hub)
    path = os.path.join(top, name) if top else None
    listed = entries(repo, name, hub=hub)
    if path is None or not os.path.lexists(path):
        if not listed:
            return _gone([], None, repo_dir(repo, hub))
        why = (
            f"not here at commit {revision[:12]}; other commits of it are, and no list of ours says what this one has"
            if revision else "not here at the cache's refs/main; other commits of it are, and no record says which "
                             "content is measured")
        return Found(ABSENT, None, None, None, why, None)
    if size_of(path) is None:
        return _gone([path], None, repo_dir(repo, hub))
    contents = {blob_sha256(other) or os.path.realpath(other) for other in {path, *listed} if size_of(other) is not None}
    why = "" if len(contents) == 1 or revision else (f"{len(contents)} versions of it are here and no record says which "
                                                     "one is measured: the one of the cache's refs/main")
    return Found(HERE, path, blob_sha256(path), None, why, path)


def _gone(listed, want, folder):
    """find() when no entry leads to bytes. `folder`: the repo's own, which can be a link to another disk as a whole."""
    for path in (*listed, folder):
        volume = missing_volume(path)
        if volume:
            return Found(AWAY, None, None, want, f"its bytes are on {volume}, a disk that is not mounted", path)
    if listed:
        return Found(ABSENT, None, None, want, "not here: the cache holds a link to a file that is gone", listed[0])
    return Found(ABSENT, None, None, want, "not here", None)


def public(why):
    """A reason of find() as a record that is published may have it (SKIPPED.txt, SESSION.json): a disk of this computer is not
    named. The log keeps the reason whole."""
    return AWAY if "that is not mounted" in why else why


def folder_key(folder):
    """The content key of an MLX folder of the cache (model_bits.content_key over its weights and settings), from the
    names of its blobs; small files are read. None when a file is missing or a big one's name does not tell its sha256."""
    import model_bits
    try:
        listed = os.listdir(folder)
        shas = {name: blob_sha256(os.path.join(folder, name)) or (
                    sha256_of(os.path.join(folder, name)) if os.path.getsize(os.path.join(folder, name)) <= SMALL else None)
                for name in model_bits.mlx_shards(listed) + [n for n in model_bits.MLX_SIDE_FILES if n in listed]}
        whole = all(size_of(os.path.join(folder, name)) for name in shas)
    except (OSError, ValueError):
        return None
    return model_bits.content_key(shas) if whole and all(shas.values()) else None


def find_folder(repo, revision, hub=None):
    """The snapshot folder with an MLX repo's content at a commit: the commit's own, else another one with the same
    content (content_at) -> its path; the commit's own path when none is here."""
    own = os.path.join(repo_dir(repo, hub), "snapshots", revision)
    want = content_at(repo, None, revision)
    if want and folder_key(own) != want["sha256"]:
        return next((folder for folder in snapshots(repo, hub) if folder_key(folder) == want["sha256"]), own)
    return own


def describe(entry):
    """An entry's content in a few words."""
    size, since = entry.get("bytes"), entry.get("since")
    return (f"sha256 {entry['sha256'][:8]}…" + (f", {size:,} bytes" if size is not None else "")
            + (f", since {since}" if since else ""))


def check_sha256(found, digest=sha256_of):
    """The sha256 of a found copy, read from its bytes when its name does not tell it (`digest`: how) -> the sha256.
    ValueError when the copy is not the wanted content."""
    sha = found.sha256 or digest(found.path)
    if found.want and sha != found.want["sha256"]:
        raise ValueError(f"{found.path} has sha256 {sha[:8]}…; measured is {describe(found.want)}")
    return sha


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("find", help="where this computer has one file, and whether it is the measured one")
    one.add_argument("repo")
    one.add_argument("file")
    one.add_argument("--revision", help="the file of this commit")
    parts = commands.add_parser("sections", help="the sha256 of each section of a .litertlm")
    parts.add_argument("file")
    args = parser.parse_args(argv)
    if args.command == "sections":
        for name, size, sha in sections(args.file):
            print(sha, f"{size:,}", name)
        return 0
    found = find(args.repo, args.file, args.revision)
    print(f"{found.state}: {found.path or '-'}")
    print(f"measured: {describe(found.want) if found.want else 'no record names this file'}")
    if found.why:
        print(found.why)
    return 0 if found.path else 1


if __name__ == "__main__":
    sys.exit(main())
