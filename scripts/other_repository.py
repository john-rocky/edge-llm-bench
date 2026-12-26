"""Which sittings go to the checkout named in this checkout's own switch file."""
import collections
import csv
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

import published_devices

LOCAL = "ops/autopilot/switch.local.json"
SUMMARY = "results/summary/device-runs.csv"
NOTE = "other repository"


def git(top, *args, index=None, optional=False, timeout=600):
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX")}
    if index:
        env["GIT_INDEX_FILE"] = str(index)
    p = subprocess.run(["git", "-C", top, *args], capture_output=True, env=env, timeout=timeout)
    if p.returncode:
        if optional:
            return ""
        raise ValueError(f"other repository: git {args[0]} failed: {p.stderr.decode(errors='replace')[:200]}")
    return p.stdout.decode(errors="replace").rstrip("\n")


def origins(top):
    out = set()
    for flags in ((), ("--push",)):
        for url in git(top, "remote", "get-url", "--all", *flags, "origin", optional=True).splitlines():
            url = url.removeprefix("file://").rstrip("/")
            if ":" in url:
                url = re.sub(r"^(ssh://[^/]+):22/", r"\1/", url)
                url = re.sub(r"^(?:\w+://)?(?:[^/@]+@)?([^/:]+)[:/]", r"\1/", url).lower()
            else:
                url = str((top / url).resolve())
            out.add(url.removesuffix(".git").rstrip("/"))
    return out


class Route:
    def __init__(self, top, value):
        self.top = top
        self.unpublished = unpublished(top)
        self.keys = self.cloud = set()
        self.identifiers = self.units = {}
        self.names = []
        self.words = set()
        self.path = None
        self.error = ""         # nobody knows whose runs are meant: everything is off
        self.broken = ""        # the place is not usable: only the runs of these devices wait
        try:
            if not isinstance(value, dict) or set(value) != {"devices", "path"}:
                raise ValueError("expected path and devices")
            keys = value["devices"]
            if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k for k in keys):
                raise ValueError("devices must be a nonempty list of keys")
            self.keys = set(keys)
            schedule = json.loads((top / "ops/dashboard-v1/schedule.json").read_text())["devices"]
            selected = [schedule[k] for k in keys if k in schedule]
            self.identifiers = {d["identifier"]: k for k in keys if (d := schedule.get(k, {})).get("identifier")}
            self.names = sorted(schedule, key=len, reverse=True)
            self.units = {d["ddp_id"]: k for k in keys if (d := schedule.get(k, {})).get("ddp_id")}
            self.words = self.keys | set(self.identifiers) | set(self.units) | {d["display"] for d in selected if d.get("display")}
            self.cloud = set(self.units)
            if any(d.get("platform") == "mac" for d in selected):
                self.cloud.add("this-mac")
            if self.keys - schedule.keys():
                raise ValueError("unknown device: " + ", ".join(sorted(self.keys - schedule.keys())))
            if len(keys) != len(self.keys):
                raise ValueError("a device is listed twice")
        except (KeyError, TypeError, AttributeError, OSError, ValueError) as e:
            self.error = f"other_repository: {e}"
            return
        try:
            if not isinstance(value["path"], str) or not value["path"].strip():
                raise ValueError("path must name a git checkout")
            self.path = (top / Path(value["path"]).expanduser()).resolve()
            self.validate()
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as e:
            self.broken = f"other_repository: {e}"

    @property
    def lost(self):
        return self.error or self.broken

    def validate(self):
        def common(repo):
            return (repo / git(repo, "rev-parse", "--git-common-dir")).resolve()

        dest = self.path
        if dest == self.top or self.top in dest.parents:
            raise ValueError("path is inside this checkout")
        if not dest.is_dir() or git(dest, "rev-parse", "--show-toplevel", optional=True) != str(dest):
            raise ValueError("path is not a git checkout")
        here = common(self.top)
        if common(dest) == here:
            raise ValueError("another worktree of the same repository")
        if origins(dest) & (origins(self.top) | {str(self.top), str(here).removesuffix(".git").rstrip("/")}):
            raise ValueError("origin points at this checkout or its origin")

    def matches(self, data):
        """Return the scheduled key, including for a cloud import with a key of its own."""
        if data.get("device_key") in self.keys:
            return data["device_key"]
        lab = data.get("ddp")
        if isinstance(lab, dict) and lab.get("id") in self.units:
            return self.units[lab["id"]]
        device = data.get("device")
        if isinstance(device, dict):
            model = device.get("modelIdentifier")
            ddp = device.get("ddp")
            unit = ddp.get("deviceId") if isinstance(ddp, dict) else None
            if unit in self.units:
                return self.units[unit]
            device = f"{model} (DDP {unit})" if unit else model
        if isinstance(device, str):
            if device in self.keys:
                return device
            if device in self.identifiers:
                return self.identifiers[device]
        key = self.identifiers.get(data.get("device_identifier"))
        if key:
            return key
        # A weekly lab phone need not have a key in the local schedule.
        campaign = str(data.get("campaign") or "")
        if "-cloud-" in campaign and self.unpublished.search(campaign + " " + published_devices.identity(data)):
            return data.get("device_key") or campaign

    def owns(self, rel):
        folder = self.top / rel
        named = False
        for path in folder.rglob("*"):
            if (".json" in path.name or ".ndjson" in path.name) and path.is_file():
                for data in records(path.read_text(errors="replace")):
                    key = self.matches(data)
                    if key:
                        return key
                    named |= bool(data.get("device_key") or data.get("device") or data.get("device_identifier"))
        if not named:
            for key in self.names:
                if re.search(rf"(^|[-_]){re.escape(key)}([-_]|$)", folder.name):
                    return key if key in self.keys else None

    def ref(self, push=True):
        if not push or not origins(self.path):
            return "HEAD"
        return "refs/remotes/origin/main"


def records(text):
    return (r for r in published_devices.records(text) if isinstance(r, dict))


def files(top, rel):
    """Lift only the exclusion of the campaign folder. Keep the rules for files inside it."""
    name = re.sub(r"([*?\\\[\]])", r"\\\1", str(rel))
    out = git(top, "--literal-pathspecs", "ls-files", "-z", "-c", "-o", "--exclude-standard",
              f"--exclude=!/{name}/", "--", rel)
    return sorted(set(filter(None, out.split("\0"))))


_routes = {}


def route(top, own=None):
    """Keep one destination for the life of a post, even if its switch file changes."""
    if not top:
        return None
    name = os.path.abspath(top)
    if name not in _routes:
        root = Path(name).resolve()
        if own is None:
            try:
                own = json.loads((root / LOCAL).read_text())
            except (OSError, ValueError):
                own = {}
        _routes[name] = Route(root, own["other_repository"]) if isinstance(own, dict) and "other_repository" in own else None
    return _routes[name]


def destination(top, rel):
    r = route(top)
    return r.path if r and not r.lost and r.owns(rel) else top


def unpublished(top):
    return published_devices.pattern(top) if (Path(top) / "devices/unpublished.tsv").is_file() else published_devices.pattern()


def guard(top, before, tree, message=None):
    """Check the results a commit proposes, changes to existing rows among them, and its message, also that of a replay. A commit
    without results may name every device, as the lines of a new release do."""
    paths = [p for p in git(top, "diff", "--no-renames", "--name-only", "-z", "--diff-filter=AMT", before, tree, "--", "results").split("\0") if p]
    if not paths:
        return None
    r = route(top)
    if r and r.error:
        return r.error
    blocked = unpublished(top)
    words = re.compile(r"(?<![a-z0-9])(?:" + "|".join(map(re.escape, r.words)) + r")(?![a-z0-9])", re.I) if r else None

    def hidden(text):
        return blocked.search(text) or words and words.search(text)

    if message is None and before == tree + "^":
        message = git(top, "show", "-s", "--format=%B", tree)
    if hidden(message or ""):
        return "the message names a device whose results stay out of this repository"
    for path in paths:
        if hidden(path):
            return f"{path} names a device whose results are not published here"
        if path.startswith("results/summary/") or path.endswith((".csv", ".tsv", ".md")):
            # Only what the commit adds counts: a rebuild moves old rows, and an old line may stand in a file that gets a new one.
            def rows(ref):
                text = git(top, "show", f"{ref}:{path}", optional=ref == before)
                if path.endswith(".csv"):
                    return collections.Counter(tuple(row) for row in csv.reader(io.StringIO(text)) if hidden(" ".join(row)))
                if path == "results/summary/own-past.json" and text:
                    from same_way import CELL
                    cells = json.loads(text)["cells"]
                    # The comparison lists can be rebuilt even when the cell and its runs stay the same.
                    lines = (json.dumps([*(cell[k] for k in CELL), cell["runs"]]) for cell in cells)
                    return collections.Counter(line for line in lines if hidden(line))
                return collections.Counter(line for line in text.splitlines() if hidden(line))
            if rows(tree) - rows(before):
                what = "row" if path.endswith(".csv") else "line"
                return f"{path} gets a {what} of a device whose results are not published here"
        elif ".json" in path or ".ndjson" in path:
            # What a record says of its device counts, not every word in the folder: an engine's log speaks of an image's pixels, and
            # a plan names the phones that a row leaves out.
            said = list(records(git(top, "show", f"{tree}:{path}")))
            if path.endswith("/SESSION.json") and any(map(published_devices.is_trial, said)):
                return f"{path} is of a trial, which is not published here"
            if any((r and r.matches(row)) or blocked.search(published_devices.identity(row)) for row in said):
                return f"{path} is a record of a device whose results are not published here"


def owed(top, rel, push):
    r = route(top)
    if r and (r.error or r.owns(rel)):
        if r.lost:
            return True
        try:
            if (r.path / git(r.path, "rev-parse", "--git-path", "dashboard-post.pending")).exists():
                return True
            here = git(r.path, "rev-parse", "--verify", f"HEAD:{rel}", optional=True)
            return not here or here != git(r.path, "rev-parse", "--verify", f"{r.ref(push)}:{rel}", optional=True)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return True


def remember(top, dirs, subset):
    """Imports and posts by hand may have no entry in the firing's queue."""
    r = route(top)
    for key in r.keys.intersection(r.names):
        mine = [d for d in dirs if r.owns(d) == key]
        if not mine:
            continue
        path = Path(top) / "logs/dashboard-job" / f"{key}-post.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        before = json.loads(path.read_text()) if path.exists() else []
        if not any(set(mine) <= set(o["dirs"]) for o in before):
            part = path.with_suffix(".other.part")
            part.write_text(json.dumps(before + [dict(dirs=mine, tries=1, extra=["--allow-subset"] if subset else [])], indent=1))
            part.replace(path)


def waiting(top, ledger):
    """The last post left a checked commit whose push did not finish."""
    r = route(top)
    if not r or r.lost or not origins(r.path):
        return []
    head = git(r.path, "rev-parse", "--verify", "HEAD", optional=True)
    for row in reversed(ledger):
        if head and row.get("bench_commit") == head and NOTE in (row.get("note") or ""):
            dirs = ["results/raw/" + name for name in row["dirs"].split()]
            if all(r.owns(d) and (r.top / d).is_dir() for d in dirs) and any(owed(top, d, True) for d in dirs):
                return dirs
            break
    return []


def rebuild(top):
    subprocess.run([sys.executable, "-B", "scripts/build_summary.py"], cwd=top, check=True, timeout=900)


def finish(repo, journal):
    """Finish just the paths of a checked tree if the post stopped while installing it."""
    if journal.exists():
        old, new = journal.read_text().split()
        head = git(repo, "rev-parse", "HEAD", optional=True)
        if head == new:
            changed = git(repo, "diff", "--no-renames", "--name-only", "-z", old, new)
            paths = list(filter(None, changed.split("\0")))
            for start in range(0, len(paths), 150):
                git(repo, "--literal-pathspecs", "restore", "--source", new, "--staged", "--worktree", "--", *paths[start:start+150])
        journal.unlink()


def link_code(top, tree):
    """What the builders read beside results/: every folder at the top of this checkout, and the lock file."""
    for name in [*git(top, "ls-tree", "-d", "--name-only", "HEAD").splitlines(), "environment.lock.json"]:
        if name != "results":
            (Path(tree) / name).symlink_to(Path(top) / name)


def build(top, repo, index, tmp):
    """The files of an index beside the code of this checkout, with the tables that the code makes of them."""
    tree, export = Path(tmp) / "other-tree", Path(tmp) / "export"
    tree.mkdir()
    git(repo, "checkout-index", "-a", f"--prefix={export}/", index=index)
    (export / "results").rename(tree / "results")
    if any(p.is_symlink() for p in (tree / "results", tree / "results/summary", tree / "results/raw")):
        raise ValueError("the other repository needs ordinary results folders")
    link_code(top, tree)
    rebuild(tree)
    return tree


def first_tables(top, path):
    """Write the tables of the runs that another checkout has committed. A person looks at them and commits them there."""
    repo = Path(path).expanduser().resolve()
    if git(repo, "status", "--porcelain", "--untracked-files=all"):
        raise ValueError("other repository is dirty")
    with tempfile.TemporaryDirectory() as tmp:
        index = Path(tmp) / "other-index"
        git(repo, "read-tree", "HEAD", index=index)
        shutil.copytree(build(top, repo, index, tmp) / "results/summary", repo / "results/summary", dirs_exist_ok=True)
    print(f"{repo}/results/summary is written. Commit it there before the first post.")


class Post:
    """Build in a temporary index. Only a complete commit reaches the checkout."""
    def __init__(self, dp, top, dirs, tmp, back, also, push):
        self.dp = dp
        self.route = r = route(top)
        r.validate()
        self.repo = repo = r.path
        self.branch = dp.branch_of(repo)
        if self.branch != "main" or dp.git_busy(repo):
            raise ValueError("other repository needs main with no git operation in progress")
        self.journal = repo / git(repo, "rev-parse", "--git-path", "dashboard-post.pending")
        finish(repo, self.journal)
        if git(repo, "status", "--porcelain", "--untracked-files=all"):
            raise ValueError("other repository is dirty")
        self.push = push and bool(origins(repo))
        self.old = old = dp.rev(repo, "HEAD")
        self.parent = old
        if self.push:
            remote = dp.rev(repo, r.ref())
            if remote and (not old or git(repo, "merge-base", old, remote) != remote):
                self.parent = remote
        self.index = index = Path(tmp) / "other-index"
        self.empty = git(repo, "write-tree", index=index)
        if old and self.parent != old:
            base = git(repo, "merge-base", old, self.parent)
            git(repo, "read-tree", "-m", "-i", "--aggressive", base, self.parent, old, index=index)
            git(repo, "reset", "-q", self.parent, "--", "results/summary", index=index)
            if git(repo, "ls-files", "-u", index=index):
                raise ValueError("the other repository has overlapping changes")
        elif self.parent:
            git(repo, "read-tree", self.parent, index=index)
        files = {p for d in dirs for p in dp.files_of(top, d) if p != f"{d}/REVIEW.md"}
        files = sorted((files | set(also)) - set(back))
        for start in range(0, len(files), 150):
            group = files[start:start+150]
            present = [p for p in group if (Path(top) / p).is_file()]
            if present:
                git(repo, f"--work-tree={top}", "--literal-pathspecs", "add", "-f", "--", *present, index=index)
            if set(group) - set(present):
                git(repo, "update-index", "--force-remove", "--", *sorted(set(group) - set(present)), index=index)
        self.tree = tree = build(top, repo, index, tmp)
        git(repo, f"--work-tree={tree}", "add", "-f", "--", "results/summary", index=index)
        self.before = git(repo, "show", f"{self.parent}:{SUMMARY}", optional=True)

    def commit(self, message):
        dp, repo, parent = self.dp, self.repo, self.parent
        msg_file = self.tree.parent / "message.txt"
        msg_file.write_text(message)
        tree = git(repo, "write-tree", index=self.index)
        new = parent
        if not parent or tree != git(repo, "rev-parse", f"{parent}^{{tree}}"):
            why = dp.run_hooks(repo, self.index, msg_file, timeout=8)
            if why:
                raise ValueError(why)
            new = git(repo, "commit-tree", tree, *(["-p", parent] if parent else []), "-F", msg_file)
        if new != self.old:
            if dp.branch_of(repo) != self.branch or git(repo, "status", "--porcelain"):
                raise ValueError("other repository changed during the post")
            part = self.journal.with_suffix(".part")
            part.write_text(f"{self.old or self.empty} {new}")
            part.replace(self.journal)
            git(repo, "update-ref", f"refs/heads/{self.branch}", new, self.old or "")
            finish(repo, self.journal)
        return new

    def send(self, sha):
        if not self.push:
            return "committed in the other repository"
        self.route.validate()
        git(self.repo, "push", "-q", "origin", f"{sha}:refs/heads/{self.branch}", timeout=18)
        return "pushed to the other repository's origin"


def keys(top):
    r = route(top)
    return r.keys if r else set()


def folders(top, push=False):
    r = route(top)
    if not r or r.lost:
        return set()
    names = git(r.path, "ls-tree", "-d", "--name-only", r.ref(push), "results/raw/", optional=True)
    return {os.path.basename(p) for p in names.splitlines()}


def prepare(top, push, dry):
    """Read the destination before the checker. Never silently drop earlier runs."""
    r = route(top)
    if git(r.path, "symbolic-ref", "--short", "HEAD", optional=True) != "main":
        raise ValueError("the other repository must be on main")
    if push and not dry and origins(r.path):
        git(r.path, "fetch", "-q", "origin", timeout=15)
    found = False
    for ref in dict.fromkeys(["HEAD", r.ref(push)]):
        text = git(r.path, "show", f"{ref}:{SUMMARY}", optional=True)
        raw = git(r.path, "ls-tree", "-d", "--name-only", ref, "results/raw/", optional=True)
        if raw and not text:
            raise ValueError(f"other repository history is missing its table. Run python3 scripts/other_repository.py {r.path} "
                             "and commit what it writes there")
        campaigns = {row.get("campaign") for row in csv.DictReader(io.StringIO(text))}
        if set(raw.splitlines()) - campaigns:
            return "warning: some runs are missing from the other repository's history table"
        found |= bool(campaigns)
    if not found:
        return "warning: no history in the other repository, checking against this checkout's committed history only"
    return "history checked against both repositories"


def history(top, rows, path=SUMMARY, push=False):
    """Add only the other checkout's own rows, once per campaign."""
    r = route(top)
    if r and not r.lost:
        for ref in ([r.ref(True)] if push else list(dict.fromkeys([r.ref(True), "HEAD"]))):
            text = git(r.path, "show", f"{ref}:{path}", optional=True)
            more = [row for row in csv.DictReader(io.StringIO(text)) if r.matches(row)
                    or not row.get("device") and row.get("campaign") and r.owns(row["campaign"])]
            replace = {row["campaign"] for row in more}
            rows = [row for row in rows if row["campaign"] not in replace] + more
    return rows


def table(top, path, text):
    """Read the same columns from both committed tables for a release."""
    incoming = csv.DictReader(io.StringIO(text or ""))
    rows = history(top, list(incoming), path, True)
    out = io.StringIO()
    fields = list(dict.fromkeys(k for row in rows for k in row)) or incoming.fieldnames
    if fields:
        writer = csv.DictWriter(out, fields)
        writer.writeheader()
        writer.writerows(rows)
    return out.getvalue()


def missing(top, known):
    """Older folders missing from a summary replaced by git, including locally excluded ones."""
    if not route(top):
        return set()
    files = git(top, "ls-files", "-o", "--directory", "-z", "--", "results/raw/*/", optional=True)
    dirs = {"/".join(p.split("/")[:3]) for p in files.split("\0") if p.count("/") >= 3}
    return {p for p in dirs - known if route(top).owns(p)}


def red_tree(top, tree, dirs, tmp):
    """A second look can span the two histories. Keep the page's input unchanged."""
    r = route(top)
    if not r or r.lost or (Path(tree).name != "other-tree" and not any(
            r.owns("results/raw/" + os.path.basename(d)) for d in dirs)):
        return tree
    root = Path(tmp) / "red-tree"
    raw = root / "results/raw"
    raw.mkdir(parents=True)
    link_code(top, root)
    text = git(top, "show", f"HEAD:{SUMMARY}", optional=True)
    rows = history(top, list(csv.DictReader(io.StringIO(text))))
    for campaign in {row.get("campaign") for row in rows} | {"results/raw/" + os.path.basename(d) for d in dirs}:
        if campaign and re.fullmatch("results/raw/[^/]+", campaign):
            source = Path(top) / campaign
            (root / campaign).symlink_to(source if source.is_dir() else r.path / campaign)
    (root / SUMMARY).parent.mkdir()
    with (root / SUMMARY).open("w", newline="") as fh:
        writer = csv.DictWriter(fh, list(dict.fromkeys(k for row in rows for k in row)))
        writer.writeheader()
        writer.writerows(rows)
    return root


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python3 scripts/other_repository.py ~/some/clone (writes the first tables of the runs that it holds)")
    first_tables(Path(__file__).resolve().parents[1], sys.argv[1])
