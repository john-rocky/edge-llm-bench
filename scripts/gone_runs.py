"""The runs whose folder is not in this checkout, and what the last commit and origin/main say about them.

The numbers of a run stand in results/summary too, its list only in its SESSION.json. When the folder is renamed, or a clone is made
without results/raw, the numbers are there and the list is not, and a run without a list looks like one by hand, which covers the
whole week. So whoever asks which list a run measured asks here as well:

  of_commit   the runs whose folder is missing here, as the last commit has them: a finished week stays finished. And those that origin/main
              has, as it was last fetched: another checkout posted them, and this one stays on its commit until the night is over
  nowhere     the runs that have no folder here and none in the commit: nobody knows what they measured, and they count for no list
  taken_away  those of the commit's folders that are gone from a checkout that should have them
"""
import glob
import json
import os
import subprocess
import time

RAW = "results/raw"
MAIN = "refs/remotes/origin/main"
_FOLDERS, _SESSIONS = {}, {}        # {top: {folder: its tree}}, {tree: its SESSION.json}: what a commit held once does not change
LIMIT_S = 5         # per git request, separate from the morning report's probe budget
SILENT_S = 600      # git did not answer in time: it is not asked again for so long
_SILENT = {}        # {top: until when}, and for a commit that can be done without {(top, commit): until when}


def git(top, *args, ask=None, about=None):
    """What git prints, b"" when it fails or there is no repository: then the commit says nothing. A hook's own GIT_DIR is not this one's.
    about: the commit that this question alone is about, whose silence is not held against the others."""
    silent = (top, about) if about else top
    if time.monotonic() < max(_SILENT.get(top, 0), _SILENT.get(silent, 0)):
        return b""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        p = subprocess.run(["git", "-C", top, *args], input=ask, capture_output=True, timeout=LIMIT_S, env=env)
    except subprocess.TimeoutExpired:
        _SILENT[silent] = time.monotonic() + SILENT_S
        return b""
    except (OSError, subprocess.SubprocessError):
        return b""
    return p.stdout if p.returncode == 0 else b""


def folders(top):
    """{name: its tree} of the folders of results/raw in the last commit, and of those that origin/main alone has."""
    out = {}
    for commit in ("HEAD", MAIN):
        said = git(top, "ls-tree", "-z", "-d", commit, f"{RAW}/", about=commit if commit == MAIN else None)
        for line in said.decode("utf-8", "replace").split("\0"):
            if "\t" in line:
                words, path = line.split("\t", 1)
                out.setdefault(os.path.basename(path), words.split()[2])
    _FOLDERS[top] = out
    return out


def read(top, trees):
    """{tree: its SESSION.json, {} where it has none or one that cannot be read}."""
    new = [t for t in trees if t not in _SESSIONS]
    if new:
        data, at, said = git(top, "cat-file", "--batch", ask="".join(f"{t}:SESSION.json\n" for t in new).encode()), 0, {}
        for t in new:
            end = data.find(b"\n", at)
            if end < 0:
                break       # git broke off: the rest is asked for again
            words, at = data[at:end].split(), end + 1
            if words[-1:] == [b"missing"]:
                said[t] = {}
                continue
            if len(words) != 3 or not words[2].isdigit():
                break
            size = int(words[2])
            if at + size >= len(data):
                break
            try:
                d = json.loads(data[at:at + size])
                if isinstance(d, dict):
                    said[t] = d
            except ValueError:
                pass  # a damaged session gives no evidence that this was a hand run
            at += size + 1
        _SESSIONS.update(said)
    return {t: _SESSIONS.get(t, {}) for t in trees}


def answered(tree):
    """True after cat-file returned a session or explicitly reported a missing file."""
    return tree in _SESSIONS


def sessions(top):
    """{results/raw/<name>: the path of its SESSION.json} of the runs whose folder is here."""
    return {f"{RAW}/{os.path.basename(os.path.dirname(f))}": f for f in glob.glob(os.path.join(top, RAW, "*", "SESSION.json"))}


def of_commit(top):
    """{results/raw/<name>: its SESSION.json in the last commit, {} for a run without one there} of the folders missing here."""
    trees = {n: t for n, t in folders(top).items() if not os.path.isdir(os.path.join(top, RAW, n))}
    said = read(top, list(trees.values()))
    return {f"{RAW}/{n}": said[t] for n, t in trees.items()}


def tree_of(top, campaign):
    """The tree of this campaign in the last lookup of HEAD, looking it up if needed."""
    known = _FOLDERS.get(top)
    return (folders(top) if known is None else known).get(os.path.basename(campaign))


def session(top, campaign):
    """The SESSION.json of a run whose folder is not here, as the last commit has it, or {}."""
    tree = tree_of(top, campaign)
    return dict(read(top, [tree])[tree]) if tree else {}


def json_in(top, tree, path, missing=None):
    """The JSON in a tracked file, or `missing` when git has no readable answer."""
    try:
        return json.loads(git(top, "show", f"{tree}:{path}"))
    except ValueError:
        return missing


def names(top, campaign, folder):
    """The names of the files in this folder of a run, here or, where the run is not here, in the last commit or on origin/main."""
    if is_here(top, campaign):
        return [os.path.basename(f) for f in glob.glob(os.path.join(top, campaign, folder, "*"))]
    tree = tree_of(top, campaign)
    return git(top, "ls-tree", "-z", "--name-only", f"{tree}:{folder}").decode("utf-8", "replace").split("\0") if tree else []


def is_here(top, campaign):
    return os.path.isdir(os.path.join(top, campaign))


def nowhere(top, campaigns):
    """Those of these runs that have no folder here and none in the last commit."""
    gone = [c for c in campaigns if not is_here(top, c)]
    known = _FOLDERS.get(top, {})
    if any(os.path.basename(c) not in known for c in gone):
        known = folders(top)
    # A missing SESSION.json has an explicit "missing" reply. No reply at all
    # cannot give a desk run the credit of a hand run for the whole week.
    read(top, list({known[os.path.basename(c)] for c in gone if os.path.basename(c) in known}))
    return {c for c in gone if not answered(known.get(os.path.basename(c)))}


def unavailable(top, campaigns):
    """Why the last commit could not be checked, if known."""
    if time.monotonic() < _SILENT.get(top, 0):
        return "git timed out"
    if any(os.path.basename(c) in _FOLDERS.get(top, {}) for c in campaigns):
        return "git could not read the session records"
    return ""


def taken_away(top, campaigns):
    """Those of these runs that the checkout should have and has not: moved, renamed or deleted, not left out of a clone on purpose."""
    gone = [c for c in campaigns if not os.path.isdir(os.path.join(top, c))]
    lost = git(top, "ls-files", "-z", "-d", "--", *gone).decode("utf-8", "replace").split("\0") if gone else []
    return {c for c in gone if any(f.startswith(f"{c}/") for f in lost)}
