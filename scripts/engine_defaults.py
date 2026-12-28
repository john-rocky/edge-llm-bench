#!/usr/bin/env python3
"""Read the maker's lines in methodology/engine-settings.tsv again at each later release.

  python3 scripts/engine_defaults.py             # read differing passages side by side
  python3 scripts/engine_defaults.py --take      # move unchanged citations to the newest version checked
  python3 scripts/engine_defaults.py --take 32   # also take row 32 after reading it and correcting its value

Exit 0 when everything was looked at, even where it differs. Exit 2 when something could not be.

A version starts a run of paths, including both versions in "a and b". A path
with its own version always belongs to the maker. Otherwise a complete path
in this checkout is ours (even in the middle of a run). A basename, or the
first directory alone, would get scripts/snapdragon/run.py and docs wrong.

Compare tokens, including comments and quoted values, in the same file.
Allow a move, spacing, blank lines and a simple assignment whose left hand
name alone changed in place. Check enclosing #if branches and common forms
of if above the lines. This is a reading aid. It cannot follow a constant
into another file, evaluate macros, infer a model's choices, or see changes
in callers. Unusual syntax, multiline strings, early returns and conditions
outside the recognised blocks can fool it. A rename could replace a setting
with an unrelated one. Review edits and ambiguous matches, even in prose.
"""
import argparse
import collections
from concurrent.futures import ThreadPoolExecutor
import csv
import difflib
import itertools
import json
from pathlib import Path
import re
import sys
import textwrap
import time

import fastest_forms
import release_watch as watch
import validate_cells

ROOT = watch.ROOT
TABLE = "methodology/engine-settings.tsv"
REPOS = {w.name: p[7:] for w in watch.WATCHED for p in w.places if p.startswith("github:")}
REPOS["mlx-vlm"] = "Blaizzy/mlx-vlm"        # its releases are not watched: it runs only with and without a helper model
REF = re.compile(r"(?:b\d+|v?\d+(?:\.\d+)+|[a-f0-9]{7,40})")
Ref = collections.namedtuple("Ref", "name tag path first last")
Change = collections.namedtuple("Change", "old new before after why")
Review = collections.namedtuple("Review", "number row name tag changes")


def references(row, root):
    """Yield each original part and all its maker's ranges, in order."""
    tags = []
    for part in row["source"].split(", "):
        *prefix, location = part.split()
        path, _, at = location.partition(":")
        if prefix:
            name = row["runtime"].lower()
            if prefix[0] in ("mlx-lm", "mlx-swift-lm", "mlx-vlm", "GenAI"):
                label = prefix.pop(0)
                name = "onnxruntime-genai" if label == "GenAI" else label
            tags = " ".join(prefix).split(" and ")
            if name not in REPOS or not all(REF.fullmatch(t) for t in tags):
                raise ValueError(f"{TABLE}: unknown maker or version in {part}")
        elif not tags or (Path(root) / path).exists():
            yield part, []
            continue
        refs = []
        for span in at.split(","):
            start, _, end = span.partition("-")
            if not 1 <= int(start) <= int(end or start):
                raise ValueError(f"{TABLE}: bad range in {part}")
            refs.extend(Ref(name, t, path, int(start), int(end or start)) for t in tags)
        yield part, refs


def local_versions(folder):
    if not Path(folder).is_dir():
        raise ValueError(f"{folder} is not a directory")
    return {name: [p.name for p in (Path(folder) / repo.replace("/", "__")).glob("*") if watch.numbers(p.name)]
            for name, repo in REPOS.items()}


def versions(root, found, lines):
    """The releases we measure, including side builds newer than the main pin, plus the maker's latest."""
    out = collections.defaultdict(set)

    def add(name, tag):
        if name not in REPOS or not fastest_forms.numbers(tag):
            return
        version = tag.split("=")[0].split("-")[0]
        if name not in ("llama.cpp", "mlx-swift-lm"):
            version = "v" + version.removeprefix("v")
        if watch.numbers(version):
            out[name].add(version)

    for f in found.values():        # release_watch reads environment.lock.json even when the network is down
        for tag in [*f.pins, f.newest]:
            add(f.name, tag)
    for file in ("android/engine-pins.json", "windows/engine-pins.json", "ops/beside-pins.json", "ops/linux-engines.json"):
        path = Path(root) / file
        if path.exists():
            for name, pins in json.loads(path.read_text(encoding="utf-8")).items():
                if name in ("windows_pins", "android_pins"):
                    for engine, tag in pins.items():
                        add(engine, tag)
                elif name in REPOS:
                    for tag, pin in pins.items():
                        # mlx-lm beside= names the core. The language package has its own release.
                        add(name, pin["packages"][name] if name == "mlx-lm" else tag)
    for path in (Path(root) / "matrices").glob("*.cells"):
        for raw in path.read_text(encoding="utf-8").splitlines():
            text = raw.partition("#")[0]
            if "engine-build=" in text or "beside=" in text:
                _, name, _, _, opts = validate_cells.parse_line(text)
                if name != "mlx-lm":
                    for key in ("engine-build", "beside"):
                        add(name, opts.get(key))
    for line in lines:
        if line["runtime"] != "mlx-lm" and (line.get("times") or line.get("status") == "fastest"):
            add("mlx-swift-lm" if line["runtime"] == "mlx-swift" else line["runtime"], line["release"])
    return out


TOKEN = re.compile(r'''"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\w+|//|==|!=|<=|>=|\+\+|--|&&|\|\||\S''')
IF = re.compile(r"(?:}\s*)?(?:if|else|elif|guard|switch|when)\b")


def guards(lines, tokens):
    """Line numbers of the open conditions at each line, also shown to the reader."""
    cpp, braces, indents, pending, closed = [], [], [], [], []
    for n, (line, words) in enumerate(zip(lines, tokens)):
        s = line.strip()
        level = len(line) - len(line.lstrip())
        above = [i for group in cpp + braces for i in group]
        above += [i for indent, i in indents if indent < level or i == n - 1]
        yield sorted(set(above))
        if not s or s.startswith("//"):
            continue
        if s.startswith("#"):
            directive = s[1:].lstrip()
            if directive.startswith("if"):
                cpp.append([n])
            elif cpp and directive.startswith(("else", "elif")):
                cpp[-1].append(n)
            elif cpp and directive.startswith("endif"):
                cpp.pop()
            continue
        if cpp and lines[n - 1].rstrip().endswith("\\"):
            cpp[-1].append(n)
        branch = []
        while indents and level <= indents[-1][0]:
            indent, i = indents.pop()
            if indent == level and s.startswith(("else", "elif")):
                branch.append(i)
        if IF.match(s):
            pending = [n]
            if "{" not in words:
                indents.extend((level, i) for i in branch + pending)
        elif pending and not s.startswith("{"):
            # A condition may span lines before the opening brace.
            if sum(tokens[i].count("(") - tokens[i].count(")") for i in pending) > 0:
                pending.append(n)
            else:
                pending = []
        for word in words:
            if word == "//":
                break
            if word == "}" and braces:
                closed = braces.pop()
            if word == "{":
                braces.append((closed if "else" in words else []) + pending)
                pending = []
        if s.endswith((";", ":")):
            pending = []


class File:
    def __init__(self, text):
        self.lines = text.splitlines()
        self.tokens = [tuple(TOKEN.findall(s)) for s in self.lines]
        self.above = list(guards(self.lines, self.tokens))
        self.indices = [i for i, t in enumerate(self.tokens) if t]
        self.words = [self.tokens[i] for i in self.indices]

    def hits(self, block):
        return [(self.indices[i], self.indices[i + len(block) - 1] + 1) for i, t in enumerate(self.words)
                if t == block[0] and self.words[i:i + len(block)] == block]

    def excerpt(self, start, stop):
        above = self.above[start]
        return ([self.tokens[i] for i in above],
                "\n".join(f"{i + 1}  {self.lines[i]}" for i in above + list(range(start, stop))))


def aligned(old, new, start, stop):
    """Where the old span went in the line diff, including replacements and insertions inside it."""
    spans = []
    for kind, a, b, c, d in difflib.SequenceMatcher(None, old, new).get_opcodes():
        if b <= start or a >= stop:
            continue
        if kind == "equal" or b - a == d - c:
            c, d = c + max(0, start - a), d - max(0, b - stop)
        spans.append((c, d))
    return spans[0][0], spans[-1][1]


def renamed(a, b):
    """One simple assignment. Never discard an identifier on the value side."""
    if "=" not in a:
        return False
    i = a.index("=") - 1
    return (0 <= i < len(a) - 2 and len(a) == len(b) and a[i].isidentifier() and b[i].isidentifier()
            and a[:i] == b[:i] and a[i + 1:] == b[i + 1:])


def compare(ref, tag, old, new):
    """A missing target file needs review. A failed request on either side says nothing about a change."""
    a, b = ref.first - 1, ref.last
    if not isinstance(old, File):
        return Change(ref, None, "", "", f"not looked at, {ref.tag} {old or 'missing source'}")
    if b > len(old.lines):
        return Change(ref, None, "", "", "not looked at, old lines outside file")
    left, before = old.excerpt(a, b)
    if not isinstance(new, File):
        return Change(ref, None, before, "", f"not looked at, {new}" if new else "file gone")
    block = [t for t in old.tokens[a:b] if t]
    if not block:
        return Change(ref, None, before, "", "empty citation")

    here, there = old.hits(block), new.hits(block)
    why = ""
    if len(here) == len(there) == 1:
        c, d = there[0]
    else:
        c, d = aligned(old.tokens, new.tokens, a, b)
        if b == a + 1 and d > c + 1 and "=" in old.tokens[a]:
            prefix = old.tokens[a][:old.tokens[a].index("=") + 1]
            matches = [i for i in range(c, d) if new.tokens[i][:len(prefix)] == prefix]
            if len(matches) == 1:
                c, d = matches[0], matches[0] + 1
            else:
                why = "ambiguous match"
        if c == d:
            return Change(ref, None, before, "", "lines gone")
        if there:
            # Repeated defaults (even just "-1,") need the corresponding neighbours too.
            neighbours = old.tokens[max(0, a - 1):b + 1] == new.tokens[max(0, c - 1):d + 1]
            same_order = len(here) == len(there) and ((a, b), (c, d)) in zip(here, there)
            if (c, d) not in there or not (neighbours or same_order):
                why = "ambiguous match"
        elif not why:
            edits = [(x, y) for x, y in zip(old.tokens[a:b], new.tokens[c:d]) if x != y]
            if b - a != d - c or len(edits) != 1 or not renamed(*edits[0]):
                why = "text changed"
    right, after = new.excerpt(c, d)
    if left != right and not why:
        why = "condition changed"
    return Change(ref, ref._replace(tag=tag, first=c + 1, last=d), before, after, why)


def read(root, targets, folder=None, backwards=False):
    """One review per table row and destination, plus the rows with no maker's lines.
    Fetch a file once per tag. Bound the whole batch as well as each curl for the morning.
    """
    rows, bare, jobs = {}, [], {}
    path = Path(root) / TABLE
    if not path.exists():
        return [], []      # a checkout before this table
    with path.open(encoding="utf-8", newline="") as fh:
        for i, row in enumerate(csv.DictReader(fh, delimiter="\t", quoting=csv.QUOTE_NONE), 2):
            rows[i] = row
            refs = [r for _, group in references(row, root) for r in group]
            if not refs:
                bare.append(f"{i} {row['runtime']} {row['setting']}")
            for r in refs:
                for tag in sorted(targets.get(r.name, ()), key=watch.numbers):
                    if fastest_forms.older(r.tag, tag) or backwards and fastest_forms.older(tag, r.tag):
                        jobs.setdefault((i, r.name, tag), []).append(r)

    end = time.monotonic() + 10

    def get(url):
        seconds = min(5, int(end - time.monotonic()))
        if seconds < 1:
            raise watch.NotRead("out of time")
        return watch.said_by(["curl", "-fsSL", "--max-time", str(seconds), url], url)

    def revision(key):
        name, commit, tag = key
        try:
            answer = json.loads(get(f"https://api.github.com/repos/{REPOS[name]}/compare/{commit}...{tag}?per_page=1"))
            if answer["status"] in ("behind", "identical"):
                return None
            if answer["status"] == "ahead" and answer["base_commit"]["sha"].startswith(commit):
                return answer["base_commit"]["sha"]
        except (watch.NotRead, *watch.SHAPE):
            pass
        return watch.NotRead(f"cannot place {commit} before {tag}")

    def fetch(key):
        name, tag, path = key
        if isinstance(tag, watch.NotRead):
            return tag
        repo = REPOS[name]
        try:
            if folder:
                return File((Path(folder) / repo.replace("/", "__") / tag / path).read_text(encoding="utf-8"))
            return File(get(f"https://raw.githubusercontent.com/{repo}/{tag}/{path}"))
        except FileNotFoundError:
            return None
        except (watch.NotRead, OSError) as e:
            return None if re.search(r"\b404\b", str(e)) else e

    with ThreadPoolExecutor(4) as pool:
        keys = {(name, r.tag, tag) for (_, name, tag), refs in jobs.items() for r in refs if not watch.numbers(r.tag)}
        commits = dict(zip(keys, pool.map(revision, keys))) if not folder else {}
        pairs = {}
        for (i, name, tag), refs in jobs.items():
            for r in refs:
                base = commits.get((name, r.tag, tag), r.tag)
                if base:
                    pairs.setdefault((i, name, tag), []).append((r, (name, base, r.path), (name, tag, r.path)))
        keys = {key for group in pairs.values() for _, a, b in group for key in (a, b)}
        files = dict(zip(keys, pool.map(fetch, keys)))
    reviews = [Review(i, rows[i], name, tag, [compare(r, tag, files[a], files[b]) for r, a, b in group])
               for (i, name, tag), group in pairs.items()]
    return reviews, bare


def inherited(row):
    """we_pass is prose. Include mixed rows where some runs leave the choice to the engine.
    A literal "none" can also be a value, so this orders the questions only.
    """
    return re.search(r"^-$|^(?:none|nothing|unset|omitted|default|no (?:flag|mask|override)|not (?:set|passed)|model choice)\b"
                     r"|on request|when requested|optional .*override|keeps ", row["we_pass"], re.I)


def title(name, row):
    # MLX has two language packages with independent releases.
    return name if name.startswith("mlx-") else row["runtime"]


def current(root, found):
    """Use the releases the caller already asked for. Only failures for makers cited in the table matter here."""
    found = {f.name: f for f in found}
    targets = versions(root, found, fastest_forms.table(Path(root) / fastest_forms.TABLE))
    reviews, bare = read(root, targets)
    failed = {f.name: f.why for f in found.values() if f.why and f.name in REPOS}
    if failed:
        with (Path(root) / TABLE).open(encoding="utf-8", newline="") as fh:
            rows = csv.DictReader(fh, delimiter="\t", quoting=csv.QUOTE_NONE)
            failed = {title(r.name, row): failed[r.name] for row in rows for _, refs in references(row, root)
                      for r in refs if r.name in failed}
    return reviews, bare, failed


def summary(reviews, failed):
    """Count settings, not rows or versions. Keep the command and count whole when the names do not fit."""
    changed, unread = collections.defaultdict(set), collections.defaultdict(set)
    first = set()
    for x in reviews:
        key = title(x.name, x.row), x.row["setting"]
        for c in x.changes:
            if c.why:
                group = unread if c.why.startswith("not looked at") else changed
                group[key].add(x.tag)
                if inherited(x.row):
                    first.add(key)
    for name in failed:
        unread[name, "latest release"] = set()

    def words(keys, group, earlier=()):
        # A setting can both differ and have an unread passage. Name it once, but say which version was unread.
        tags, settings = collections.defaultdict(set), collections.defaultdict(list)
        for key in keys:
            name, setting = key
            tags[name].update(group[key])
            if key not in earlier:
                settings[name].append(setting + (" (left to the engine)" if key in first and key in changed else ""))
        out = []
        named = {name for name, _ in earlier}
        for name, versions in tags.items():
            tags_together = " and ".join(sorted(versions, key=watch.numbers))
            label = tags_together if name in named and tags_together else f"{name} {tags_together}".strip()
            out.append(": ".join(filter(None, (label, ", ".join(settings[name])))))
        if len(keys) < len(group):
            out.append(f"{len(group) - len(keys)} more")
        return "; ".join(out)

    keys = sorted(changed, key=lambda k: k not in first)
    missing = sorted(unread, key=lambda k: k not in first)
    while True:
        text = words(keys, changed)
        if changed:
            text += ". Read them: `python3 scripts/engine_defaults.py`"
        if unread:
            text += (" — " if text else "") + "not looked at: " + words(missing, unread, keys)
        if len(text) <= 300:
            return [text] if text else []
        # Leave room to name an unread passage too.
        if len(missing) > 1 or not keys:
            missing.pop()
        else:
            keys.pop()


def report(root, found):
    """At most one line for the morning, even if a page or the table cannot be read."""
    try:
        if not (Path(root) / TABLE).is_file():
            return [f"not looked at: {TABLE} is missing"]
        reviews, _, failed = current(root, found)
        return summary(reviews, failed)
    except Exception as e:  # noqa: BLE001 - a broken table must not cost the morning
        return [f"not looked at: {TABLE}: {type(e).__name__}: {' '.join(str(e).split())}"[:300]]


def show(reviews, bare):
    if not any(c.why for x in reviews for c in x.changes):
        print("All the passages read the same." if reviews else "No new passages to read.")
        return
    for x in reviews:
        for c in x.changes:
            if not c.why:
                continue
            where = x.row["where"] or "all tools"
            print(f"\n{x.number} {x.row['setting']} ({where}) — {REPOS[x.name]} {c.old.path} — {c.why}")
            print(f"We pass {x.row['we_pass']}. Table default {x.row['makers_default']}.")
            left, right = [c.old.tag] + c.before.splitlines(), [x.tag] + c.after.splitlines()
            for a, b in itertools.zip_longest(left, right, fillvalue=""):
                for old, new in itertools.zip_longest(textwrap.wrap(a, 62), textwrap.wrap(b, 62), fillvalue=""):
                    print(f"{old:<62} | {new}")
    if bare:
        print(f"\nRows without maker's lines ({len(bare)})")
        print("\n".join(bare))


def updated(row, root, moves):
    """Rebuild only the source column. Keep local citations verbatim and make each new tag's scope explicit."""
    parts, seen = [], set()
    for part, refs in references(row, root):
        if not refs:
            parts.append(part)
        groups = collections.defaultdict(list)
        for ref in refs:
            r = moves.get(ref, ref)
            if r not in seen:
                groups[r.name, r.tag, r.path].append(str(r.first) if r.first == r.last else f"{r.first}-{r.last}")
                seen.add(r)
        for (name, tag, path), spans in groups.items():
            label = {"MLX": name + " ", "ONNX Runtime": "GenAI "}.get(row["runtime"], "")
            parts.append(f"{label}{tag} {path}:" + ",".join(spans))
    return ", ".join(parts)


def take(root, reviews, named):
    """Take the highest release for each citation. A single doubt holds the entire row across all versions."""
    by_row = collections.defaultdict(list)
    rows = {}
    for x in reviews:
        rows[x.number] = x.row
        by_row[x.number].extend(x.changes)
    path = Path(root) / TABLE
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    column = lines[0].rstrip().split("\t").index("source")
    taken = []
    for number, changes in by_row.items():
        if any(not c.new or c.why == "ambiguous match" or not fastest_forms.older(c.old.tag, c.new.tag)
               or c.why and number not in named for c in changes):
            continue
        row = rows[number]
        moves = {c.old: c.new for c in sorted(changes, key=lambda c: watch.numbers(c.new.tag))}
        fields = lines[number - 1].rstrip("\n").split("\t")
        if fields != list(row.values()):
            raise ValueError(f"{TABLE} changed during the reading")
        fields[column] = updated(row, root, moves)
        lines[number - 1] = "\t".join(fields) + "\n"
        taken.append(number)
    missing = set(named) - set(taken)
    if missing:
        raise ValueError(f"no unambiguous new lines for rows {sorted(missing)}, nothing written")
    if taken:
        path.write_text("".join(lines), encoding="utf-8")
    return taken


def as_dict(review):
    def change(c):
        return dict(c._asdict(), old=c.old._asdict(), new=c.new and c.new._asdict())
    return dict(review._asdict(), changes=[change(c) for c in review.changes])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--take", nargs="*", type=int, metavar="ROW", help="take matching lines and the numbered rows you read")
    mode.add_argument("--version", nargs=2, metavar=("RUNTIME", "TAG"), help="show one version, even an older one")
    ap.add_argument("--makers", metavar="DIR", help="read DIR/owner__repository/tag/path without asking the network")
    ap.add_argument("--json", metavar="FILE", help="write each review, including the matching lines, into FILE")
    args = ap.parse_args(argv)
    try:
        if not (Path(ROOT) / TABLE).is_file():
            raise ValueError(f"{TABLE} is missing")
        failed = {}
        if args.version or args.makers:
            targets = local_versions(args.makers) if args.makers else {}
            if args.version:
                name, tag = args.version[0].lower(), args.version[1]
                if name not in REPOS or not watch.numbers(tag):
                    ap.error(f"unknown runtime or version: {name} {tag}")
                if args.makers and tag not in targets[name]:
                    raise ValueError(f"{args.makers} has no files for {name} {tag}")
                targets = {name: [tag]}
            reviews, bare = read(ROOT, targets, args.makers, backwards=bool(args.version))
        else:
            reviews, bare, failed = current(ROOT, watch.look())
        releases = [f"Latest {name} release not looked at, {why}" for name, why in failed.items()]
        unread = [f"{x.number} {x.row['setting']} {x.name} {x.tag} {c.old.path}: {c.why}"
                  for x in reviews for c in x.changes if c.why.startswith("not looked at")]
        unknown = releases + unread
        for why in releases if args.take is None else unknown:
            print(why)
        taken = []
        if args.take is None:
            show(reviews, bare)
        else:
            taken = take(ROOT, reviews, args.take)
            print("Updated rows" if taken else "No rows updated.", *taken)
        if args.json:
            with open(args.json, "w", encoding="utf-8") as fh:
                json.dump({"reviews": [as_dict(x) for x in reviews], "without_maker": bare, "not_read": unknown, "taken": taken},
                          fh, indent=1, ensure_ascii=False)
                fh.write("\n")
        return 2 if unknown else 0
    except (watch.NotRead, OSError, csv.Error, *watch.SHAPE) as e:
        print(f"engine_defaults: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
