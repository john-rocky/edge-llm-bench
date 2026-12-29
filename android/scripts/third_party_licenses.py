#!/usr/bin/env python3
"""Write and check THIRD_PARTY_LICENSES.txt for the LiteRT-LM Android archives.

write  reads a finished bazel build of the two tools and lists every outside repository whose code is
       in them: the objects, archives and Rust libraries on each tool's link line, and the headers
       those objects included (their .d files). Each repository brings the licence files at its root
       and in the folders of the files that were used (a Rust crate: every licence file in it). The
       toolchain (NDK, Rust standard library), the prebuilt libraries (components named in
       release_licenses/extra/) and the GPU accelerator's own notices (--aar) are added.
       Licence files are not all: a notice that stands only inside a compiled source file (another
       author's part of a library) is found by reading the headers of those files, and a file of
       LiteRT-LM that says it is a port of other code is named for a person.
check  reads the written file and the shipped binaries. A library whose name stands in a binary and
       has no component in the file is a failure, and so is a component without a licence text.
diff   lists new components, licence kinds and copyright holders, and components whose terms changed.

android/scripts/README-release-litert-lm-android.md has the commands."""
import argparse
from collections import Counter
import fnmatch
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
COPYRIGHT_LINE = re.compile(r"(?i)spdx-filecopyrighttext:|copyright\s*(\(c\)|\u00a9)|(copyright|\u00a9|\(c\))\s*(19|20)\d\d")
# a comment that states its own terms
GRANT = re.compile(r"(?i)permission is hereby granted|permission to use, copy|redistribution and use in source and binary"
                   r"|this software is provided .as-is|boost software license")
PORTED = re.compile(r"(?i)\b(port of|ported from|adapted from|borrowed from|code (is |was )?(copied|taken|derived) from"
                    r"|(copied|taken|derived) from (https?://|\[\d+\]))")
# words that tell what a licence allows
TERMS = re.compile(r"\b((sub)?licen[sc]\w*|permi\w*|commercial\w*|restrict\w*|prohibit\w*|provided|must|shall|may|only|condition\w*"
                   r"|grant\w*|warrant\w*|(re)?distribut\w*|terms|used?|public domain|copyleft|sell\w*|sold|(re)?sale|forbid\w*|modif\w*|cannot|fees?"
                   r"|royalt\w*|requir\w*)\b")
SOURCES = (".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".inc", ".inl", ".rs", ".s", ".S", ".cl")
NOTICES_IN_SOURCES = "Notices in its source files"
UNSETTLED = "THIRD_PARTY_LICENSES.unsettled.txt"
MIRROR = "https://storage.googleapis.com/mirror.tensorflow.org/github.com/"
TOOL_FILES = ("litert_lm_main", "litert_lm_advanced_main")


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
                item.setdefault("url", next((u for u in listed if u.startswith("https://github.com/")), listed[0]))
        facts[match[1]] = item
    return facts


def crate_of(repository):
    match = re.fullmatch(r"crate_index__(.+?)-(\d+\.\d+\.\d+(?:[-+].*)?)", repository)
    return (match[1], match[2]) if match else None


def version_and_source(repository, facts):
    crate = crate_of(repository)
    if crate:
        return crate[1], f"https://crates.io/crates/{crate[0]}/{crate[1]}"
    url = (facts.get("url") or facts.get("remote", "")).replace(MIRROR, "https://github.com/")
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


def read_extra(root, build=None):
    """release_licenses/extra/<name>/: COMPONENT.json and the licence files beside it.
    "when" keeps an entry to the builds it is true of: "tags", "uses" (a compiled file's path), "rust"
    (the toolchain's version), "library" (a prebuilt library of the checkout). "read_for" is the sha256
    of the library the version was read from: with another one the entry says the version is not known.
    BUILD: {"tag", "used", "rust", "libraries": {name: sha256}}; without it every entry."""
    found = []
    for folder in (root / "extra").glob("*"):
        facts = json.loads(read_text(folder / "COMPONENT.json"))
        when, read_for = facts.pop("when", {}), facts.pop("read_for", None)
        if build is not None:
            if "tags" in when and build["tag"] not in when["tags"]:
                continue
            if "uses" in when and not any(re.search(when["uses"], path) for path in build["used"]):
                continue
            if "rust" in when and build["rust"] != when["rust"]:
                continue
            if "library" in when and when["library"] not in build["libraries"]:
                continue
            if read_for and build["libraries"].get(when["library"]) != read_for:
                print(f"{facts['name']}: {when['library']} is not the one its version was read from", file=sys.stderr)
                facts["version"] = "not known"
                facts["note"] = (f"{when['library']} records no version. The text is the one at a commit that Dawn "
                                 "47996901d43199f8ef87e8c197d4cc26f2431f11 (2026-10-07) pins; which commit this "
                                 "library holds is not known.")
        files = [(path.name, read_text(path)) for path in sorted(folder.iterdir()) if path.name != "COMPONENT.json"]
        for name in facts.pop("shared_files", ()):
            files.append((name, read_text(root / name)))
        # the entries of every build first, then those of this tag's own sources, each by folder name
        found.append((bool(set(when) - {"library"}), folder.name, {**facts, "files": files}))
    return [component for _, _, component in sorted(found, key=lambda item: item[:2])]


def comment_blocks(text):
    """The comments of a C, C++, Rust or assembler file, the lines of one place together."""
    blocks, block, inside = [], [], False
    for line in text.split("\n"):
        stripped = line.strip()
        if inside:
            body, end, _ = stripped.partition("*/")
            block.append(re.sub(r"^\*+ ?", "", body))
            inside = not end
        elif stripped.startswith("//"):
            block.append(re.sub(r"^//[/!]* ?", "", stripped))
        elif stripped.startswith("/*"):
            body, end, _ = stripped[2:].partition("*/")
            block.append(body.lstrip("*! "))
            inside = not end
        elif block:
            blocks.append(block)
            block = []
    if block:
        blocks.append(block)
    return blocks


def holder_key(line):
    """Who a copyright line names, without the years and the word itself."""
    text = re.sub(r"(?i)spdx-filecopyrighttext:|copyright|\(c\)|\u00a9|all rights reserved|<[^>]*>", " ", line)
    text = re.sub(r"(?i)\b(19|20)\d\d\b(\s*[-\u2013,]\s*(present\b)?)*", " ", text)
    return re.sub(r"^by ", "", " ".join(re.sub(r"\W+", " ", text).split()).lower())


def named_holders(texts):
    return " | ".join(holder_key(line) for text in texts for line in text.split("\n"))


def asks_for_lines(licence):
    """Whether a binary has to carry the copyright lines: Apache-2.0 and MPL-2.0 ask for none."""
    if re.search(r"Apache-2\.0 OR |OR Apache-2\.0", licence):
        return False
    return not set(filter(None, re.split(r" / | OR | AND |/", licence))) <= {"Apache-2.0", "MPL-2.0"}


def source_file(path, execroot, external, workspace):
    """(repository, path inside it, the file) of a compiled source file, else None."""
    if path.startswith("/") or not path.endswith(SOURCES):
        return None
    repository, inner = split_repository(path)
    for file in (execroot / path, (external / repository if repository else workspace) / inner):
        if file.is_file():
            return repository, inner, file
    return None


def source_notices(used, components, execroot, external, workspace, extra_texts):
    """Adds to each component the notices that stand only inside its compiled source files: every
    holder that no text of the component (or of release_licenses/extra) names, where its licence asks
    for the line in a binary; and every comment that states terms of its own, whole."""
    owners = {component["repository"]: component for component in components if "repository" in component}
    named = {repository: named_holders([*(text for _, text in component["files"]), *extra_texts])
             for repository, component in owners.items()}
    lines, blocks = {}, {}
    for path in sorted(used):
        found = source_file(path, execroot, external, workspace)
        if not found or found[0] not in owners:
            continue
        repository, inner, file = found
        text = read_text(file)
        if not COPYRIGHT_LINE.search(text):
            continue
        for block in comment_blocks(text):
            fresh = [(holder_key(line), line.strip()) for line in block if COPYRIGHT_LINE.search(line)]
            fresh = [(key, line) for key, line in fresh if len(key) > 2 and key not in named[repository]]
            if not fresh:
                continue
            if GRANT.search(" ".join(" ".join(block).split())):
                whole = "\n".join(line.rstrip() for line in block).strip("\n")
                blocks.setdefault(repository, {}).setdefault(" ".join(whole.split()), (inner, whole))
            elif asks_for_lines(owners[repository]["licence"]):
                for key, line in fresh:
                    lines.setdefault(repository, {}).setdefault(key, (line, inner))
    for repository in sorted({*lines, *blocks}, key=str.lower):
        parts = [f"{line}\n    in {inner}" for _, (line, inner) in sorted(lines.get(repository, {}).items())]
        parts += [f"From {inner}:\n\n{whole}" for inner, whole in sorted(blocks.get(repository, {}).values())]
        owners[repository]["files"] = [*owners[repository]["files"], (NOTICES_IN_SOURCES, "\n\n".join(parts))]


def ported_files(used, execroot, external, workspace):
    """{path: words}: LiteRT-LM's own compiled files that say they come from other code."""
    found = {}
    for path in sorted(used):
        source = source_file(path, execroot, external, workspace)
        if not source or source[0]:
            continue
        for block in comment_blocks(read_text(source[2])):
            flat = " ".join(" ".join(block).split())
            if match := PORTED.search(flat):
                found[source[1]] = flat[max(0, match.start() - 80):match.end() + 100]
    return found


def unsettled(mentions, root=LICENSE_ROOT):
    """The mentions that release_licenses/provenance.json {path pattern: what was done} does not settle."""
    table = root / "provenance.json"
    settled = json.loads(read_text(table)) if table.is_file() else {}
    return {path: words for path, words in mentions.items()
            if not any(fnmatch.fnmatch(path, pattern) for pattern in settled)}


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
    crates = Counter(crate_of(repository)[0] for repository in repositories if crate_of(repository))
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
            # two versions of one crate need two names
            name = (f"{crate[0]} {crate[1]} (Rust crate)" if crates[crate[0]] > 1 else
                    f"{crate[0]} (Rust crate)") if crate else repository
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

def render_head(tag, count, shipped, pregpu_only):
    words = ("none", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
    same = words[len(shipped)] if len(shipped) < len(words) else str(len(shipped))
    return [f"Third-party notices for the LiteRT-LM {tag} command-line tools for Android arm64",
            "that https://github.com/john-rocky/edge-llm-bench publishes in two archives:", "",
            f"  litert-lm-{tag}-android-arm64.tar.gz",
            f"      {', '.join(shipped)}",
            f"  litert-lm-{tag}-pregpu-android-arm64.tar.gz",
            f"      the same {same} and {', '.join(pregpu_only)}", "",
            "The tools are built from Google's LiteRT-LM and contain the libraries listed here. Each entry",
            "gives the library's version (when known), its source, its licence, and which of the files above",
            "hold it (\"In\"). A text that two entries share is printed once: \"SAME TEXT: A = B / C\" means",
            "that file A of this entry is the same, word for word, as file C printed under entry B.", "",
            f"{count} components:"]


def render(tag, components, shipped=(*TOOL_FILES, "libwebgpu_dawn.so"), pregpu_only=("libLiteRtClGlAccelerator.so",)):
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
    head = render_head(tag, len(components), shipped, pregpu_only)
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
    versions = " ".join(f"{c['name']} {c['version']}" for c in components)
    found_in_sources = " ".join(c["texts"].get(NOTICES_IN_SOURCES, "") for c in components)
    holders = {rule["component"]: rule["holder"] for rule in table["names"].values() if rule.get("holder")}
    for binary in binaries:
        data = Path(binary).read_bytes()
        for mark, wanted in name_marks(data, table):
            if not any(re.search(wanted, key) for key in keys) and not (
                    wanted in holders and holders[wanted] in found_in_sources):
                problems.append(f"{Path(binary).name}: '{mark}' stands in it and no component matches {wanted}")
        # the Rust standard library's own dependencies are prebuilt: only these paths name their versions
        for crate, version in sorted(set(re.findall(rb"/rust/deps/([A-Za-z0-9_-]+?)-(\d+\.\d+\.\d+)(?![\d.])", data))):
            wanted = f"{crate.decode()} {version.decode()}"
            if not re.search(rf"(?<![\w-]){re.escape(wanted)}(?![\d.])", versions):
                problems.append(f"{Path(binary).name}: '/rust/deps/{wanted.replace(' ', '-')}' stands in it "
                                f"and no component names {wanted}")
    return problems


def text_kinds(body):
    kinds = set(filter(None, spdx(body).split(" / ")))
    kinds.update(kind for kind, mark in OTHER_KINDS.items() if re.search(mark, body))
    return kinds


def file_kinds(components):
    kinds = set()
    for component in components:
        if component["name"].endswith(" (Rust crate)"):  # a crate states its licence itself
            kinds.update(re.split(r" OR | AND |/", component["licence"]))
        for body in component["texts"].values():
            kinds.update(text_kinds(body))
    return kinds


def crate_name(name):
    """NAME without the version that a second version of a crate adds to it."""
    return re.sub(r" \d+\.\d+\.\d+\S*( \(Rust crate\))$", r"\1", name)


def held_matter(text):
    """(component names, licence kinds, {copyright line: a component that carries it}) of a file."""
    components = parse(text)
    names, lines = set(), {}
    for component in components:
        names.add(crate_name(component["name"]))
        for body in component["texts"].values():
            for line in body.split("\n"):
                if COPYRIGHT_LINE.search(line):
                    lines.setdefault(holder_key(line), component["name"])
    return names, file_kinds(components), lines


def licence_entries(parts):
    """Resolve shared texts so each component can be compared under its own name."""
    files = {f"{c['name']} / {path}": body for c in parts for path, body in c["texts"].items()}
    entries = {}
    for component in parts:
        shared = {path: files.get(key, "") for path, key in component["same"].items()}
        entries[component["name"]] = component["licence"], component["texts"] | shared
    return entries


def declared_kinds(licence):
    return set(re.split(r" OR | AND | */ *", licence))


STANDARD = {"Apache-2.0": "LICENSE-APACHE", "MIT": "LICENSE-MIT"}      # the plain texts of two licences, in the folder of the Rust library


def unwrapped(line):
    """LINE without comment marks, spacing and capitals."""
    return " ".join(re.sub(r"^[\s#*/;!|>\"'.-]+", "", line).split()).lower()


def changed_licences(before, after):
    def kinds(files):
        return {kind for body in files.values() for kind in text_kinds(body)}

    def terms(files):
        return {line for path, body in files.items() for line in body.split("\n")
                if line.strip() and not COPYRIGHT_LINE.search(line)
                and not (path == NOTICES_IN_SOURCES and line.startswith("    in "))}

    def differs(entry, old_entry):
        (licence, files), (old_licence, old_files) = entry, old_entry
        if licence != old_licence or kinds(files) - kinds(old_files) - declared_kinds(old_licence):
            return True
        # A line can move between files without changing the component's terms.
        unknown = {path: body for path, body in files.items() if not spdx(body)}
        if unknown and terms(unknown) - terms(old_files):
            return True
        # Beside a licence that spdx() knows, a line about terms counts when the component did not have it.
        standard = [read_text(LICENSE_ROOT / "rust" / STANDARD[kind]) for kind in declared_kinds(old_licence) & STANDARD.keys()]
        old_lines = [unwrapped(line) for body in [*old_files.values(), *standard] for line in body.split("\n")]
        read, whole = set(old_lines), " ".join(filter(None, old_lines))
        return any(TERMS.search(line) and line not in read and line not in whole for line in map(unwrapped, terms(files)))

    earlier = {}
    for name, entry in before.items():
        earlier.setdefault(crate_name(name), []).append(entry)
    def previous(name):
        return [before[name]] if name in before else earlier.get(crate_name(name), [])

    return {name for name, entry in after.items() if (old := previous(name))
            and entry not in old and all(differs(entry, other) for other in old)}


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
    changed = changed_licences(licence_entries(parse(old)), licence_entries(parse(new)))
    if changed:
        found.append(f"changed licence texts in: {some(changed)}")
    return found


def plain(old, new):
    def check_new(licence, files):
        require(declared_kinds(licence) <= allowed, "unknown declaration")
        found, notice = set(), False
        for path, body in files.items():
            flat = " ".join(body.split())
            require(not any(re.search(mark, flat, re.I) for mark in OTHER_KINDS.values()), "other licence")
            require(not re.search(r"\b(no (?:commercial|resale|sale|redistribution|distribution)|non[- ]?commercial"
                                  r"|not for (?:sale|commercial)|(?:research|academic|personal|educational) (?:use|purposes) only"
                                  r"|forbidden|prohibited)\b", flat, re.I), "additional restriction")
            if Path(path).name.upper() in ("NOTICE", "NOTICE.TXT", "NOTICE.MD"):
                require(spdx(body) in ("", "Apache-2.0") and not GRANT.search(" ".join(body.split())), "other terms")
                notice = True
            else:
                for text in re.split(r"\n(?=From .+:\n|.*\n    in )", body) if path == NOTICES_IN_SOURCES else [body]:
                    found.update(spdx(text).split(" / "))
        require(found <= allowed and (not notice or "Apache-2.0" in found), "unknown terms")

    try:
        old_parts, new_parts = parse(old), parse(new)
        for parts in (old_parts, new_parts):
            require(not entry_problems(parts) and len({c["name"] for c in parts}) == len(parts), "unclear entry")
        before, after = licence_entries(old_parts), licence_entries(new_parts)
        if changed_licences(before, after):
            return False
        known = file_kinds(old_parts)
        allowed = known & {"Apache-2.0", "MIT", "BSD-2-Clause", "BSD-3-Clause"}
        require(file_kinds(new_parts) <= known, "new licence kind")
        for name in after.keys() - before.keys():
            check_new(*after[name])
        return True
    except LicenseError:
        return False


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
    toolchain = toolchain_components(Path(args.ndk), used, external)
    workspace = Path(args.workspace)
    libraries = {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                 for path in (workspace / "prebuilt/android_arm64").glob("*.so")}
    extra = read_extra(LICENSE_ROOT, {
        "tag": args.tag, "used": sorted(used), "libraries": libraries,
        "rust": next((c["version"] for c in toolchain if c["name"] == "Rust standard library"), None)})
    source_notices(used, components, execroot, external, workspace, [text for c in extra for _, text in c["files"]])
    components += toolchain + extra
    if args.aar:
        components.append(aar_component(args.aar, args.aar_version))
    files = {}
    if args.sums:
        files["shipped"] = sums_names(args.sums)
        if args.pregpu_sums:
            files["pregpu_only"] = sorted(set(sums_names(args.pregpu_sums)) - set(files["shipped"]))
    text = render(args.tag, components, **files)
    out = Path(args.out) if args.out else license_path(args.tag)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    mentions = unsettled(ported_files(used, execroot, external, workspace))
    if mentions:
        out.with_name(UNSETTLED).write_text("".join(f"{path}: {words}\n" for path, words in mentions.items()),
                                            encoding="utf-8")
        print(f"files of LiteRT-LM that say they come from other code, for a person ({out.with_name(UNSETTLED)}): "
              + ", ".join(mentions))
    else:
        out.with_name(UNSETTLED).unlink(missing_ok=True)
    if args.inventory:
        rows = [{key: value for key, value in item.items() if key != "files"}
                | {"files": [name for name, _ in item["files"]]} for item in components]
        Path(args.inventory).write_text(json.dumps(rows, indent=1) + "\n", encoding="utf-8")
    print(f"{out}: {len(components)} components, {len(text.encode())} bytes")
    return 0


def sums_names(path):
    """The file names of a SHA256SUMS, the two tools first."""
    names = [line.split(maxsplit=1)[1].strip().lstrip("*") for line in read_text(Path(path)).splitlines() if line]
    return sorted(names, key=lambda name: (name not in TOOL_FILES, TOOL_FILES.index(name) if name in TOOL_FILES else 0, name))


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
        print("nothing new: no new component, licence kind or copyright holder and no changed licence terms")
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
    make.add_argument("--sums", help="SHA256SUMS of the standard archive: its files are named at the head")
    make.add_argument("--pregpu-sums", help="SHA256SUMS of the -pregpu archive")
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
