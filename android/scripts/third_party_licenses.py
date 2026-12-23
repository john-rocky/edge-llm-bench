#!/usr/bin/env python3
"""Write and check THIRD_PARTY_LICENSES.txt for the LiteRT-LM Android archives.

write  reads a finished bazel build of the two tools and lists every outside repository whose code is
       in them: the objects, archives and Rust libraries on each tool's link line, and the headers
       those objects included (their .d files). Each repository brings the licence files at its root
       and in the folders of the files that were used (a Rust crate: every licence file in it). The
       toolchain (NDK, Rust standard library), the prebuilt libraries (components named in
       release_licenses/extra/) and the GPU accelerator's own notices (--aar) are added.
check  reads the written file and the shipped binaries. A library whose name stands in a binary and
       has no component in the file is a failure, and so is a component without a licence text.
diff   names what a file holds that an earlier one did not: components, licence kinds, copyright lines.

android/scripts/README-release-litert-lm-android.md has the commands."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import zipfile

SCRIPTS = Path(__file__).resolve().parent
LICENSE_ROOT = SCRIPTS / "release_licenses"
NAME = "THIRD_PARTY_LICENSES.txt"
TARGETS = ("//runtime/engine:litert_lm_main", "//runtime/engine:litert_lm_advanced_main")
FLAGS = ("--config=android_arm64", "--enable_platform_specific_config",
         "--copt=-ULITERT_DISABLE_OPENCL_SUPPORT")
COMPONENT = "===== COMPONENT: "
BEGIN = "----- BEGIN FILE: "
END = "----- END FILE -----"
SAME = "----- SAME TEXT: "
GPU_COMPONENT = "LiteRT GPU accelerator and what it carries"
LICENSE_FILE = re.compile(r"(?i)^(licen[cs]es?|copying|copyright|notice|unlicense|patents|third[-_]party[-_]notices?)"
                          r"([-._].*)?$")
NOT_TEXT = re.compile(r"(?i)\.(h|hpp|c|cc|cpp|py|rs|bzl|sh|json|yaml|yml|toml|js|java|kt|tpl|in)$")
LINKED = (".o", ".a", ".lo", ".rlib", ".so")
# licence kinds that spdx() does not name and that a person has to see when they are new
OTHER_KINDS = {"GPL": r"GNU GENERAL PUBLIC LICENSE", "LGPL": r"GNU (LESSER|LIBRARY) GENERAL PUBLIC",
               "AGPL": r"GNU AFFERO", "Creative Commons": r"Creative Commons", "EPL": r"Eclipse Public License",
               "CDDL": r"COMMON DEVELOPMENT AND DISTRIBUTION"}
COPYRIGHT_LINE = re.compile(r"(?i)copyright\s*(\(c\)|\u00a9)|(copyright|\u00a9|\(c\))\s*(19|20)\d\d")


class LicenseError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise LicenseError(message)


# ---------------------------------------------------------------------------- reading the build

def artifact_paths(graph):
    fragments = {item["id"]: item for item in graph.get("pathFragments", [])}
    cache = {}

    def path(fragment_id):
        parts = []
        current = fragment_id
        while current and current not in cache:
            parts.append(current)
            current = fragments[current].get("parentId", 0)
        prefix = cache.get(current, "")
        for item in reversed(parts):
            prefix = f"{prefix}/{fragments[item]['label']}" if prefix else fragments[item]["label"]
            cache[item] = prefix
        return cache.get(fragment_id, prefix)

    return {item["id"]: path(item["pathFragmentId"]) for item in graph.get("artifacts", [])}


def depset_expander(graph):
    depsets = {item["id"]: item for item in graph.get("depSetOfFiles", [])}

    def expand(ids):
        seen, out, stack = set(), [], list(ids)
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            item = depsets[current]
            out.extend(item.get("directArtifactIds", []))
            stack.extend(item.get("transitiveDepSetIds", []))
        return out

    return expand


def parse_depfile(text):
    """The prerequisites of a .d file (make syntax: a backslash joins lines and escapes a space)."""
    text = text.replace("\\\r\n", " ").replace("\\\n", " ")
    found = []
    for line in text.splitlines():
        _, colon, rest = line.partition(": ")
        if colon:
            found.extend(part.replace("\\ ", " ") for part in re.split(r"(?<!\\)\s+", rest.strip()) if part)
    return found


def used_files(graph, tools, read_depfile):
    """{path: set of tools}: every file on a tool's link line, the objects of its archives and the
    files those objects were compiled from. read_depfile(path) gives a .d file's text or None."""
    paths = artifact_paths(graph)
    expand = depset_expander(graph)
    producer = {}
    for action in graph.get("actions", []):
        for output in action.get("outputIds", []):
            producer[output] = action
    used = {}
    for tool in tools:
        links = [action for action in graph.get("actions", [])
                 if action.get("mnemonic") == "CppLink"
                 and any(paths[out].endswith(f"/runtime/engine/{tool}") and "-exec" not in paths[out]
                         for out in action.get("outputIds", []))]
        require(len(links) == 1, f"expected one link action of {tool}, found {len(links)}")
        queue = [item for item in expand(links[0].get("inputDepSetIds", []))
                 if paths[item].endswith(LINKED)]
        seen = set()
        while queue:
            item = queue.pop()
            if item in seen:
                continue
            seen.add(item)
            used.setdefault(paths[item], set()).add(tool)
            action = producer.get(item)
            if action is None:
                continue
            mnemonic = action.get("mnemonic")
            if mnemonic == "CppArchive":
                queue.extend(child for child in expand(action.get("inputDepSetIds", []))
                             if paths[child].endswith(".o"))
            elif mnemonic == "CppCompile":
                dotd = [paths[out] for out in action.get("outputIds", []) if paths[out].endswith(".d")]
                text = read_depfile(dotd[0]) if dotd else None
                if text is None:  # no .d file: every declared input, which names more, never less
                    names = [paths[child] for child in expand(action.get("inputDepSetIds", []))]
                else:
                    names = parse_depfile(text)
                for name in names:
                    used.setdefault(name, set()).add(tool)
    return used


def split_repository(path):
    """('com_google_absl', 'absl/base/call_once.h'), or ('', path) for the workspace's own file."""
    path = re.sub(r"^.*?bazel-out/[^/]+/(?:bin|genfiles)/", "", path)
    match = re.search(r"(?:^|/)external/([^/]+)/(.*)$", path)
    if match:
        return match[1], match[2]
    return "", path


def license_files(root, used, recursive=False):
    """Licence files of one repository: at its root and in every folder above a used file."""
    folders = {Path()}
    for name in used:
        parent = Path(name).parent
        while parent != Path() and not parent.is_absolute() and ".." not in parent.parts:
            folders.add(parent)
            parent = parent.parent
    if recursive:
        for current, directories, _ in os.walk(root):
            directories.sort()
            folders.add(Path(current).relative_to(root))
    found = []
    for folder in sorted(folders):
        base = root / folder
        if not base.is_dir():
            continue
        for entry in sorted(base.iterdir()):
            if not LICENSE_FILE.match(entry.name) or NOT_TEXT.search(entry.name):
                continue
            if entry.is_file():
                found.append((folder / entry.name).as_posix())
            elif entry.is_dir() and entry.name.lower() in ("license", "licenses"):
                found.extend((folder / entry.name / child.name).as_posix()
                             for child in sorted(entry.iterdir())
                             if child.is_file() and not NOT_TEXT.search(child.name))
    return found


def spdx(text):
    """The licence a text is, by its own words; '' when this function does not know it."""
    flat = " ".join(text.split())
    names = []
    if "Apache License" in flat and "Version 2.0" in flat:
        names.append("Apache-2.0")
    if "Mozilla Public License" in flat and "2.0" in flat:
        names.append("MPL-2.0")
    if "Permission is hereby granted, free of charge" in flat:
        names.append("MIT")
    if "Redistribution and use in source and binary forms" in flat:
        names.append("BSD-3-Clause" if re.search(r"(?i)neither the name|may not be used to endorse", flat)
                     else "BSD-2-Clause")
    if "This software is provided 'as-is'" in flat or "This software is provided \"as-is\"" in flat:
        names.append("Zlib")
    if "This is free and unencumbered software" in flat:
        names.append("Unlicense")
    if "Boost Software License" in flat:
        names.append("BSL-1.0")
    if "UNICODE LICENSE" in flat.upper():
        names.append("Unicode")
    return " / ".join(names)


def rule_facts(text):
    """{repository: {attr: value}} from `bazel query --output=build` of //external rules."""
    facts = {}
    for block in re.split(r"(?m)^\)\s*$", text):
        match = re.search(r'(?m)^\s*name = "([^"]+)"', block)
        if not match:
            continue
        item = {}
        for key in ("commit", "tag", "version", "remote", "url", "sha256", "strip_prefix"):
            value = re.search(rf'(?m)^\s*{key} = "([^"]*)"', block)
            if value:
                item[key] = value[1]
        urls = re.search(r'(?ms)^\s*urls = \[(.*?)\]', block)
        if urls:
            listed = re.findall(r'"([^"]+)"', urls[1])
            if listed:
                item.setdefault("url", next((u for u in listed if "github.com" in u), listed[0]))
        facts[match[1]] = item
    return facts


def crate_of(repository):
    match = re.fullmatch(r"crate_index__(.+?)-(\d+\.\d+\.\d+(?:[-+].*)?)", repository)
    return (match[1], match[2]) if match else None


def version_and_source(repository, facts):
    crate = crate_of(repository)
    if crate:
        return crate[1], f"https://crates.io/crates/{crate[0]}/{crate[1]}"
    url = facts.get("url") or facts.get("remote", "")
    version = facts.get("commit") or facts.get("tag") or facts.get("version")
    if not version:
        match = re.search(r"/(?:archive|releases/download)/(?:refs/tags/)?([^/]+?)(?:\.tar\.[a-z0-9]+|\.zip)?(?:/|$)", url)
        version = match[1] if match else (f"sha256 {facts['sha256']}" if facts.get("sha256") else "")
    return version, url


def trusted_facts(facts, repositories, cache, stated):
    """`bazel query` can show a rule that a later line of the WORKSPACE declared after the repository
    was already made: protobuf and zlib at v0.21.0. An archive the build really took stands in the
    download cache under its sha256. A repository whose rule does not has to be stated in
    release_licenses/overrides.json ("versions"), with the sha256 of the archive that was taken."""
    downloaded = lambda digest: (cache / "content_addressable/sha256" / digest / "file").is_file()
    trusted, unknown = {}, []
    for repository in repositories:
        given = stated.get(repository, {})
        rule = facts.get(repository, {})
        if given.get("sha256") and downloaded(given["sha256"]):
            trusted[repository] = {"version": given["version"], "url": given["source"]}
        elif rule.get("commit") or (rule.get("sha256") and downloaded(rule["sha256"])):
            trusted[repository] = rule
        else:
            unknown.append(repository)
    for repository in unknown:
        print(f"version of {repository} not read from its rule; release_licenses/overrides.json \"versions\" can "
              "state it", file=sys.stderr)
        trusted[repository] = {"version": "not read from its rule", "url": facts.get(repository, {}).get("url", "")}
    return trusted


def read_text(path):
    return path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")


def notice_in(path):
    """The licence words of a file that is not a licence file: all of a text file; of a header, its
    first comment block that says Copyright."""
    text = read_text(path)
    if path.suffix not in (".h", ".c", ".cc", ".hpp"):
        return text
    for block in re.findall(r"(?s)/\*.*?\*/", text):
        if "Copyright" in block:
            return block
    raise LicenseError(f"{path}: no comment block with a copyright line")


def read_extra(root):
    """release_licenses/extra/<name>/: COMPONENT.json and the licence files beside it."""
    components = []
    for folder in sorted((root / "extra").glob("*")):
        facts = json.loads(read_text(folder / "COMPONENT.json"))
        files = [(path.name, read_text(path)) for path in sorted(folder.iterdir()) if path.name != "COMPONENT.json"]
        for name in facts.pop("shared_files", ()):
            files.append((name, read_text(root / name)))
        components.append({**facts, "files": files})
    return components


def aar_component(aar, version):
    with zipfile.ZipFile(aar) as archive:
        files = [(name, archive.read(name).decode("utf-8", errors="replace").replace("\r\n", "\n"))
                 for name in ("LICENSE", "THIRD_PARTY_NOTICE.txt")]
    return {"name": GPU_COMPONENT, "version": version,
            "source": f"com.google.ai.edge.litert:litert-gpu:{version} on Google Maven",
            "licence": "Apache-2.0, and the notices in its THIRD_PARTY_NOTICE.txt",
            "found": "libLiteRtClGlAccelerator.so (the -pregpu archive)", "files": files}


def collect(used, external, workspace, facts, overrides, main_component):
    """Components of the repositories that have a used file. external: the folder of the fetched
    repositories; workspace: the checkout (files that are not under external/)."""
    repositories = {}
    for path, tools in used.items():
        if path.startswith("/"):
            continue  # the toolchain's own headers: the NDK component
        repository, inner = split_repository(path)
        entry = repositories.setdefault(repository, {"files": set(), "tools": set()})
        entry["files"].add(inner)
        entry["tools"] |= tools
    components, missing = [], []
    for repository in sorted(repositories, key=str.lower):
        entry = repositories[repository]
        if repository in overrides.get("toolchain", ()):
            continue
        root = external / repository if repository else workspace
        if not root.is_dir():
            missing.append(repository)
            continue
        crate = crate_of(repository)
        # "not_linked": a licence file of the repository that covers only files no binary is made of
        skipped = overrides.get("not_linked", {}).get(repository, {})
        names = [name for name in license_files(root, entry["files"], recursive=bool(crate)) if name not in skipped]
        files = [(name, read_text(root / name)) for name in names]
        declared = ""
        if crate and (root / "Cargo.toml").is_file():
            match = re.search(r'(?m)^license = "([^"]+)"', read_text(root / "Cargo.toml"))
            declared = match[1] if match else ""
        for name in overrides.get("from_repository", {}).get(repository, ()):
            files.append((name, notice_in(root / name)))
        for name, path in overrides.get("files", {}).get(repository, {}).items():
            files.append((name, read_text(LICENSE_ROOT / path)))
        if not files:
            missing.append(repository)
            continue
        if repository:
            version, source = version_and_source(repository, facts.get(repository, {}))
            name = f"{crate[0]} (Rust crate)" if crate else repository
        else:
            version, source, name = main_component["version"], main_component["source"], main_component["name"]
        licence = declared or " / ".join(sorted({item for _, text in files for item in spdx(text).split(" / ") if item}))
        component = {"name": name, "repository": repository, "version": version, "source": source,
                     "licence": licence or "as stated in the text below",
                     "found": ", ".join(sorted(entry["tools"])), "files": files}
        if "MPL-2.0" in component["licence"] or any("MPL-2.0" in spdx(text) for _, text in files):
            require(source, f"{repository}: MPL-2.0 needs a source link")
            component["mpl_source"] = source
        components.append(component)
    require(not missing, "no licence file for: " + ", ".join(missing)
            + " (add it under release_licenses/ and name it in release_licenses/overrides.json)")
    return components


# ---------------------------------------------------------------------------- the file

def render(tag, components):
    seen = {}
    body = []
    for component in components:
        body.append(f"{COMPONENT}{component['name']} =====")
        for key, label in (("repository", "Bazel repository"), ("version", "Version"), ("source", "Source"),
                           ("licence", "Licence"), ("found", "In"),
                           ("mpl_source", "Source of the MPL-2.0 files"), ("note", "Note")):
            if component.get(key):
                body.append(f"{label}: {component[key]}")
        body.append("")
        for name, text in component["files"]:
            text = text.strip("\n")
            require(text.strip(), f"{component['name']}: {name} is empty")
            require(not any(line.startswith((COMPONENT, BEGIN, SAME)) or line == END for line in text.split("\n")),
                    f"{component['name']}: {name} holds a line that marks this file's own parts")
            key = hashlib.sha256(text.encode("utf-8")).hexdigest()
            if key in seen:
                body.append(f"{SAME}{name} = {seen[key]} -----")
            else:
                seen[key] = f"{component['name']} / {name}"
                body.extend([f"{BEGIN}{name} -----", text, END])
        body.append("")
    head = [f"Third-party notices for the LiteRT-LM {tag} Android arm64 archives of this release.",
            "", "Made by android/scripts/third_party_licenses.py from the build. A text that two components",
            "share is written once; the second names where it stands.", "",
            f"{len(components)} components:"]
    head.extend(f"  {item['name']}  |  {item.get('version', '')}  |  {item.get('licence', '')}"
                for item in components)
    return "\n".join([*head, "", *body]).rstrip("\n") + "\n"


def parse(text):
    """[{name, repository, version, texts: {file: text}, same: {file: 'component / file'}}]"""
    components, current, name, lines = [], None, None, []
    for line in text.split("\n"):
        if name is not None:
            if line == END:
                current["texts"][name] = "\n".join(lines)
                name, lines = None, []
            else:
                lines.append(line)
        elif line.startswith(COMPONENT):
            current = {"name": line[len(COMPONENT):].removesuffix(" ====="), "repository": "",
                       "version": "", "licence": "", "texts": {}, "same": {}}
            components.append(current)
        elif current is None:
            continue
        elif line.startswith(BEGIN):
            name = line[len(BEGIN):].removesuffix(" -----")
        elif line.startswith(SAME):
            own, _, other = line[len(SAME):].removesuffix(" -----").partition(" = ")
            current["same"][own] = other
        elif line.startswith("Bazel repository: "):
            current["repository"] = line.partition(": ")[2]
        elif line.startswith("Version: ") and not current["texts"] and not current["same"]:
            current["version"] = line.partition(": ")[2]
        elif line.startswith("Licence: ") and not current["texts"] and not current["same"]:
            current["licence"] = line.partition(": ")[2]
    require(name is None, f"a text does not end: {name}")
    return components


def accelerator_version(text):
    """The litert-gpu version whose notices the file holds, '' when it holds none."""
    return next((item["version"] for item in parse(text) if item["name"] == GPU_COMPONENT), "")


def entry_problems(components):
    problems = []
    if not components:
        return ["the file has no component"]
    texts = {f"{c['name']} / {name}": text for c in components for name, text in c["texts"].items()}
    for component in components:
        own = [text for text in component["texts"].values() if text.strip()]
        shared = []
        for name, other in component["same"].items():
            if texts.get(other, "").strip():
                shared.append(other)
            else:
                problems.append(f"{component['name']}: {name} points to '{other}', which has no text")
        if not own and not shared:
            problems.append(f"{component['name']}: no licence text")
    return problems


def name_marks(data, table):
    """[(what stands in the binary, what a component's name or repository must match)]"""
    data = b"\n".join(re.findall(rb"[\x20-\x7e]{4,}", data))  # the printable runs, as `strings` gives them
    found = {}
    for match in re.finditer(rb"external/([A-Za-z0-9_.+~-]+)", data):
        repository = match[1].decode()
        found[f"external/{repository}"] = rf"^{re.escape(repository)}$"
    for match in re.finditer(rb"registry/src/[^/\x00]+/([A-Za-z0-9_-]+?)-\d+\.\d+\.\d+", data):
        crate = match[1].decode()
        found[f"crate {crate}"] = (rf"^(crate_index__{re.escape(crate)}-.*|{re.escape(crate)})$"
                                   if crate != "compiler_builtins" else r"Rust standard library")
    for match in re.finditer(rb"third_party/([A-Za-z0-9_+-]+)/", data):
        folder = match[1].decode()
        found[f"third_party/{folder}"] = table["folders"].get(folder, rf"(?i)^{re.escape(folder)}$")
    for label, rule in table["names"].items():
        if re.search(rule["mark"].encode(), data):
            found[label] = rule["component"]
    return sorted(found.items())


def check(text, binaries, table):
    components = parse(text)
    problems = entry_problems(components)
    keys = [value for c in components for value in (c["name"], c["repository"]) if value]
    for binary in binaries:
        data = Path(binary).read_bytes()
        for mark, wanted in name_marks(data, table):
            if not any(re.search(wanted, key) for key in keys):
                problems.append(f"{Path(binary).name}: '{mark}' stands in it and no component matches {wanted}")
    return problems


def held_matter(text):
    """(component names, licence kinds, {copyright line: a component that carries it}) of a file."""
    names, kinds, lines = set(), set(), {}
    for component in parse(text):
        names.add(component["name"])
        if component["name"].endswith(" (Rust crate)"):  # a crate states its licence itself
            kinds.update(re.split(r" OR | AND |/", component["licence"]))
        for body in component["texts"].values():
            kinds.update(filter(None, spdx(body).split(" / ")))
            kinds.update(kind for kind, mark in OTHER_KINDS.items() if re.search(mark, body))
            for line in body.split("\n"):
                if COPYRIGHT_LINE.search(line):
                    flat = " ".join(re.sub(r"^[\W_]+", "", line).split()).lower()
                    lines.setdefault(flat, component["name"])
    return names, kinds, lines


def news(old, new, most=8):
    """What the file NEW holds that OLD did not, as names only."""
    (old_names, old_kinds, old_lines), (names, kinds, lines) = held_matter(old), held_matter(new)

    def some(items):
        items = sorted(items, key=str.lower)
        return ", ".join(items[:most]) + (f" and {len(items) - most} more" if len(items) > most else "")

    added = names - old_names
    found = []
    if added:
        found.append(f"new components: {some(added)}")
    if kinds - old_kinds:
        found.append(f"new licence kinds: {some(kinds - old_kinds)}")
    holders = {lines[line] for line in lines.keys() - old_lines.keys()} - added
    if holders:
        found.append(f"new copyright lines in: {some(holders)}")
    return found


def previous_file(tag, root=LICENSE_ROOT):
    """The committed file of the newest tag before TAG, or None."""
    def number(name):
        match = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)(-.+)?", name)
        return tuple(map(int, match.groups()[:3])) if match else None

    earlier = [(number(path.parent.name), path) for path in root.glob(f"v*/{NAME}")]
    earlier = [item for item in earlier if item[0] and item[0] < number(tag)]
    return max(earlier)[1] if earlier else None


def read_table(root=LICENSE_ROOT):
    return json.loads(read_text(root / "names.json"))


def license_path(tag, root=LICENSE_ROOT):
    return root / tag / NAME


# ---------------------------------------------------------------------------- commands

def bazel_runner(args):
    prefix = [args.bazelisk]
    if args.output_user_root:
        prefix.append(f"--output_user_root={args.output_user_root}")
    if args.output_base:
        prefix.append(f"--output_base={args.output_base}")

    def run(*command):
        line = [*prefix, *command]
        print("+ " + shlex.join(map(str, line)), flush=True)
        result = subprocess.run(line, cwd=args.workspace, capture_output=True, text=True,
                                env={**os.environ, "ANDROID_NDK_HOME": str(Path(args.ndk).resolve())})
        require(result.returncode == 0, f"bazel {command[0]} ended {result.returncode}: {result.stderr[-2000:]}")
        return result.stdout

    return run


def write(args):
    require(bool(args.aar) == bool(args.aar_version), "--aar and --aar-version go together")
    run = bazel_runner(args)
    info = dict(line.split(": ", 1) for line in run("info", "output_base", "execution_root").splitlines() if ": " in line)
    execroot, output_base = Path(info["execution_root"]), Path(info["output_base"])
    query = f"deps(set({' '.join(TARGETS)}))"
    graph = json.loads(run("aquery", *FLAGS, "--output=jsonproto", "--include_commandline=false", query))

    def read_depfile(path):
        file = execroot / path
        return read_text(file) if file.is_file() else None

    tools = [target.rpartition(":")[2] for target in TARGETS]
    used = used_files(graph, tools, read_depfile)
    overrides = json.loads(read_text(LICENSE_ROOT / "overrides.json"))
    external = output_base / "external"
    repositories = sorted({split_repository(path)[0] for path in used if not path.startswith("/")} - {""})
    plain = [name for name in repositories
             if not crate_of(name) and name not in overrides.get("toolchain", ())
             and (external / name).is_dir()]
    facts = {}
    try:  # one query for all: each is a start of its own under --batch
        wanted = " ".join(f"//external:{repository}" for repository in plain)
        facts.update(rule_facts(run("query", f"set({wanted})", "--output=build")))
    except LicenseError:
        for repository in plain:
            try:
                facts.update(rule_facts(run("query", f"//external:{repository}", "--output=build")))
            except LicenseError as error:
                print(f"no rule for {repository}: {error}", file=sys.stderr)
    cache = Path(run("info", "repository_cache").strip())
    facts = trusted_facts(facts, plain, cache, overrides.get("versions", {}))
    commit = subprocess.check_output(["git", "-C", args.workspace, "rev-parse", "HEAD"], text=True).strip()
    main_component = {"name": "LiteRT-LM", "version": f"{args.tag} ({commit})",
                      "source": "https://github.com/google-ai-edge/LiteRT-LM"}
    components = collect(used, external, Path(args.workspace), facts, overrides, main_component)
    components += toolchain_components(Path(args.ndk), used, external)
    components += read_extra(LICENSE_ROOT)
    if args.aar:
        components.append(aar_component(args.aar, args.aar_version))
    text = render(args.tag, components)
    out = Path(args.out) if args.out else license_path(args.tag)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    if args.inventory:
        rows = [{key: value for key, value in item.items() if key != "files"}
                | {"files": [name for name, _ in item["files"]]} for item in components]
        Path(args.inventory).write_text(json.dumps(rows, indent=1) + "\n", encoding="utf-8")
    print(f"{out}: {len(components)} components, {len(text.encode())} bytes")
    return 0


def toolchain_components(ndk, used, external):
    components = []
    notices = [ndk / "NOTICE", *sorted(ndk.glob("toolchains/llvm/prebuilt/*/NOTICE"))]
    files = [(path.relative_to(ndk).as_posix(), read_text(path)) for path in notices if path.is_file()]
    require(files, f"{ndk}: no NOTICE file")
    revision = re.search(r"Pkg\.Revision\s*=\s*(\S+)", read_text(ndk / "source.properties"))
    components.append({"name": "Android NDK (libc++, compiler runtime, system headers)",
                       "version": revision[1] if revision else "", "source": "https://developer.android.com/ndk",
                       "licence": "as stated in the notices below", "found": "both tools", "files": files})
    rust = sorted({split_repository(path)[0] for path in used
                   if re.search(r"/lib/rustlib/.*\.(rlib|a)$", path) and not path.startswith("/")})
    if rust:
        # The toolchain carries no licence text of the library itself: the committed ones are rust-lang/rust's.
        version = re.search(r"libLLVM-\d+-rust-(\d+\.\d+\.\d+)", " ".join(
            path.name for path in (external / rust[0] / "lib").glob("libLLVM*")))
        stated = (LICENSE_ROOT / "rust/VERSION").read_text().strip()
        used_version = version[1] if version else stated
        note = "" if used_version == stated else f"The licence texts are those of rust-lang/rust {stated}."
        files = [(path.name, read_text(path)) for path in sorted((LICENSE_ROOT / "rust").iterdir())
                 if path.name != "VERSION"]
        components.append({"name": "Rust standard library", "repository": rust[0], "version": used_version,
                           "source": f"https://github.com/rust-lang/rust/tree/{used_version}",
                           "licence": "MIT OR Apache-2.0", "found": "both tools", "note": note, "files": files})
    return components


def run_check(args):
    problems = check(read_text(Path(args.file)), args.binary, read_table())
    for problem in problems:
        print(f"RED: {problem}")
    print(f"{args.file}: {len(args.binary)} binaries read, {len(problems)} problems")
    return 1 if problems else 0


def run_diff(args):
    found = news(read_text(Path(args.old)), read_text(Path(args.new)), most=10**6)
    for line in found:
        print(line)
    if not found:
        print("nothing new: no component, licence kind or copyright line that the earlier file did not hold")
    return 3 if found else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("write", help="write the file from a finished build")
    make.add_argument("tag")
    make.add_argument("--workspace", required=True, help="the LiteRT-LM checkout that was built")
    make.add_argument("--ndk", required=True)
    make.add_argument("--bazelisk", default="bazelisk")
    make.add_argument("--output-user-root")
    make.add_argument("--output-base")
    make.add_argument("--aar", help="litert-gpu AAR whose accelerator the -pregpu archive ships; "
                      "leave out for a tag whose archives take none from Google Maven")
    make.add_argument("--aar-version", default="", help="its version")
    make.add_argument("--out", help="default: release_licenses/TAG/" + NAME)
    make.add_argument("--inventory", help="also write the component list as JSON")
    make.set_defaults(run=write)
    read = commands.add_parser("check", help="check a written file against the shipped binaries")
    read.add_argument("file")
    read.add_argument("binary", nargs="+")
    read.set_defaults(run=run_check)
    compare = commands.add_parser("diff", help="name what NEW holds that OLD did not; exit 3 when it holds any")
    compare.add_argument("old")
    compare.add_argument("new")
    compare.set_defaults(run=run_diff)
    args = parser.parse_args(argv)
    try:
        return args.run(args)
    except (LicenseError, OSError, zipfile.BadZipFile) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
