"""The source side of a version search: which commit of each library a LiteRT-LM tree compiles, and the line of commits
from one tree to another. Read from local clones where there are any, else file by file from GitHub, kept in a cache.

Which commit is compiled is not the one LiteRT names: LiteRT-LM's WORKSPACE runs TensorFlow's tf_workspace macros, and
the first declaration of a repository wins. So for XNNPACK and its companions the order is LiteRT-LM's own http_archive,
if it stands before tf_workspace3(), else TensorFlow's pin at TENSORFLOW_REF. LiteRT's own pin is not read by such a
build. A build made here says it once more from bazel itself (android/scripts/build_litert_lm_step.sh, lib_* lines),
and the two are compared (builds.pin_conflicts).
"""
import os
import re
import subprocess
import urllib.error
import urllib.request

LITERT_LM = "google-ai-edge/LiteRT-LM"
TENSORFLOW = "tensorflow/tensorflow"
REPOS = {"litert_lm": LITERT_LM, "XNNPACK": "google/XNNPACK", "litert": "google-ai-edge/LiteRT"}
# the libraries TensorFlow's macros declare for a CPU build, and their folder below third_party/
CPU_LIBS = {"XNNPACK": "xnnpack", "KleidiAI": "kleidiai", "pthreadpool": "pthreadpool", "slinky": "slinky", "cpuinfo": "cpuinfo"}
CONSTANTS = {"litert": "LITERT_REF", "org_tensorflow": "TENSORFLOW_REF", "ml_drift": "ML_DRIFT_COMMIT"}
SHA = re.compile(r"^[0-9a-f]{40}$")
NOT_CODE = re.compile(r"(^|/)(tests?|bench(marks)?|testdata)/|[-_]test\.|(^|/)(BUILD|CMakeLists)|\.(bazel|bzl|md|txt|sh|ya?ml)$")
ALIASES = {  # an operator's name in a profile -> how commits name it
    "batch-matrix-multiply": r"batch[-_ ]?mat(rix)?[-_ ]?mul|(?<![a-z])bmm(?![a-z])",
    "fully-connected": r"fully[-_ ]?connected|(?<![a-z])fc(?![a-z])", "softmax": r"soft[-_ ]?max", "convert": r"(?<![a-z])convert(?![a-z])|unary[-_ ]?elementwise",
    "convolution": r"(?<![a-z])conv(olution)?(2d)?(?![a-z])"}


class Unknown(Exception):
    """A fact that could not be read. Never replaced by a guess."""


def archive_commit(text, name):
    """(commit, position) of the http_archive that declares a repository, or None."""
    m = re.search(r'name\s*=\s*"%s"' % re.escape(name), text)
    if not m:
        return None
    rest = text[m.end():]
    stop = re.search(r"\n\s*(?:tf_)?http_archive\(|\n\)|\n    \)", rest)
    block = rest[:stop.start()] if stop else rest
    sha = re.search(r'strip_prefix\s*=\s*"[^"]*?-?([0-9a-f]{40})"', block) or re.search(r"/([0-9a-f]{40})[./]", block)
    return (sha.group(1), m.start()) if sha else None


class Sources:
    """clones = {"litert_lm" | "XNNPACK" | "litert": folder of a local clone}; cache = folder for files read over HTTP."""

    def __init__(self, clones=None, cache=None):
        self.clones = {k: v for k, v in (clones or {}).items() if v and os.path.isdir(v)}
        self.cache, self.said = cache, {}

    def git(self, name, *args):
        """git in a clone. An answer is kept: a walk asks the same thing of the same commits many times."""
        if (name, *args) in self.said:
            return self.said[(name, *args)]
        if name not in self.clones:
            option = "--src <folder>" if name == "litert_lm" else f"--clone {name}=<folder>"
            raise Unknown(f"no local clone of {REPOS.get(name, name)} ({option} names one)")
        r = subprocess.run(["git", "-C", self.clones[name], *args], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                           env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
        if r.returncode:
            raise Unknown(f"git {' '.join(args[:3])} in {REPOS.get(name, name)}: {r.stderr.strip().splitlines()[-1:] or r.returncode}")
        self.said[(name, *args)] = r.stdout
        return r.stdout

    def text(self, repo, ref, path):
        """One file of a repository at a commit."""
        for name, slug in REPOS.items():
            if slug == repo and name in self.clones:
                try:
                    return self.git(name, "show", f"{ref}:{path}")
                except Unknown:
                    break
        kept = os.path.join(self.cache, repo.replace("/", "__"), ref, path) if self.cache else None
        if kept and os.path.isfile(kept):
            with open(kept, encoding="utf-8") as fh:
                return fh.read()
        try:
            with urllib.request.urlopen(f"https://raw.githubusercontent.com/{repo}/{ref}/{path}", timeout=60) as resp:
                body = resp.read().decode("utf-8")
        except (urllib.error.URLError, OSError) as exc:
            raise Unknown(f"{repo} {ref[:9]} {path}: {exc}")
        if kept:
            os.makedirs(os.path.dirname(kept), exist_ok=True)
            with open(kept, "w", encoding="utf-8") as fh:
                fh.write(body)
        return body

    # ------------------------------------------------------------ which commit of each library

    def _tensorflow_pin(self, tf_ref, name):
        macros = self.text(TENSORFLOW, tf_ref, "tensorflow/workspace2.bzl")
        here = archive_commit(macros, name)
        if here:
            return here[0]
        m = re.search(r'load\("(@xla)?//third_party/%s:workspace\.bzl"' % re.escape(CPU_LIBS[name]), macros, re.I)
        if not m:
            raise Unknown(f"TensorFlow {tf_ref[:9]} declares no {name} that this tool can read")
        folder = "third_party/xla/third_party" if m.group(1) else "third_party"
        hit = archive_commit(self.text(TENSORFLOW, tf_ref, f"{folder}/{CPU_LIBS[name]}/workspace.bzl"), name)
        if not hit:
            raise Unknown(f"TensorFlow {tf_ref[:9]}: no commit in the {name} declaration")
        return hit[0]

    def pins(self, ref):
        """{library: {"commit": sha or None, "from": where it was read, or why not}} of a LiteRT-LM commit."""
        out = {}
        workspace = self.text(LITERT_LM, ref, "WORKSPACE")
        constants = dict(re.findall(r'^([A-Z_]+)\s*=\s*"([0-9a-f]{40})"', workspace, re.M))
        for name, const in CONSTANTS.items():
            out[name] = {"commit": constants.get(const), "from": f"LiteRT-LM WORKSPACE {const}" if const in constants
                         else f"LiteRT-LM WORKSPACE has no {const}"}
        macros = re.search(r"^tf_workspace3\(\)", workspace, re.M)
        for name in CPU_LIBS:
            own = archive_commit(workspace, name)
            try:
                if own and not macros:
                    raise Unknown("no tf_workspace3() in the WORKSPACE: the order of the declarations is not known")
                if own and own[1] < macros.start():
                    out[name] = {"commit": own[0], "from": "LiteRT-LM WORKSPACE, before TensorFlow's macros"}
                elif own:
                    raise Unknown("declared after TensorFlow's macros: which one is used has to come from bazel")
                else:
                    out[name] = {"commit": self._tensorflow_pin(constants.get("TENSORFLOW_REF") or "", name),
                                 "from": "TensorFlow's pin at TENSORFLOW_REF"}
            except Unknown as exc:
                out[name] = {"commit": None, "from": str(exc)}
        return out

    def companion(self, commit):
        """The KleidiAI commit an XNNPACK commit was written against, from its own MODULE.bazel."""
        hit = archive_commit(self.text(REPOS["XNNPACK"], commit, "MODULE.bazel"), "KleidiAI")
        if not hit:
            raise Unknown(f"XNNPACK {commit[:9]}: MODULE.bazel names no KleidiAI commit")
        return hit[0]

    # ------------------------------------------------------------ the line of commits

    def commit(self, name, ref):
        out = self.git(name, "log", "-1", "--format=%H%x00%P%x00%cs%x00%s", f"{ref}^{{commit}}").rstrip("\n").split("\0")
        return {"sha": out[0], "parents": out[1].split(), "date": out[2], "subject": out[3]}

    def line(self, name, old, new):
        """Every tree from old to new such that two neighbours are one commit apart. Two releases often sit on two release
        branches, and a library pin can move back: then the line first goes back from old to where the two histories
        part (every step takes one commit OUT) and from there forward to new (every step brings one IN). Merges count
        as one step, on their first parent. -> [{"sha", "date", "subject", "step"}], step = None for old, else
        {"in" | "out": the commit that makes the difference to the tree before it}."""
        old, new = self.commit(name, old)["sha"], self.commit(name, new)["sha"]
        base = self.git(name, "merge-base", old, new).strip()
        if not SHA.match(base):
            raise Unknown(f"{old[:9]} and {new[:9]} have no common history here (a shallow clone?)")

        def walk(tip):
            """tip .. base on first parents, tip first; base is the last entry."""
            out, cur = [], self.commit(name, tip)
            while cur["sha"] != base:
                out.append(cur)
                if not cur["parents"] or len(out) > 20000:
                    raise Unknown(f"{tip[:9]}: its first-parent line does not meet {base[:9]}")
                cur = known.get(cur["parents"][0]) or self.commit(name, cur["parents"][0])
            return out + [cur]
        known = {}
        for tip in (old, new):
            for row in self.git(name, "log", "--first-parent", "--format=%H%x00%P%x00%cs%x00%s", tip, f"^{base}").splitlines():
                sha, parents, date, subject = row.split("\0")
                known[sha] = {"sha": sha, "parents": parents.split(), "date": date, "subject": subject}
        back, on = walk(old), walk(new)[::-1]
        points = [dict(back[0], step=None)]
        points += [dict(tree, step={"out": gone["sha"]}) for gone, tree in zip(back, back[1:])]
        points += [dict(tree, step={"in": tree["sha"]}) for tree in on[1:]]
        return [{k: p[k] for k in ("sha", "date", "subject", "step")} for p in points]

    def touching(self, name, points, operator):
        """The points whose commit touches an operator: its name (or a short form of it, ALIASES) in a path, the function a
        changed place lies in or a changed line, outside tests and build files. named = in the subject as well. A commit
        can move an operator's speed without naming it: these are the ones worth trying first, not the only ones."""
        want = re.compile(ALIASES.get(re.sub(r"[-_ ]+", "-", operator.lower()), re.escape(operator)), re.I)
        of = {(p.get("step") or {}).get("in") or p["sha"]: p for p in points}
        if not of:
            return []
        text = self.git(name, "show", "--first-parent", "-m", "--format=%x00%H%x00%s", "-U0", *of).split("\0")[1:]
        out = []
        for sha, body in zip(text[::2], text[1::2]):
            hit, code = None, False
            for line in body.splitlines()[1:]:
                if line.startswith("diff --git "):
                    code = not NOT_CODE.search(line.rsplit(" b/", 1)[-1])
                if code and (line[:2] == "@@" or line[:1] in "+-d") and want.search(line):
                    hit = line[:160]
                    break
            if hit:
                out.append(dict(of[sha], touches=hit, named=bool(want.search(body.split("\n", 1)[0]))))
        return out

    def inside(self, name, sha):
        """The commits a merge brought in (empty for an ordinary commit)."""
        c = self.commit(name, sha)
        if len(c["parents"]) < 2:
            return []
        rows = self.git(name, "log", "--format=%H%x00%cs%x00%s", f"{c['parents'][0]}..{sha}").splitlines()
        return [dict(zip(("sha", "date", "subject"), r.split("\0"))) for r in rows if not r.startswith(sha)]
