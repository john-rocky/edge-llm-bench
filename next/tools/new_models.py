#!/usr/bin/env python3
"""Find new models that this bench can compare, and add them to the lists.

    python3 next/tools/new_models.py [--shared] [--dry-run] [--named ORG/NAME ...] [--leave-out FILE] [--most N]

Reads the phone and the desktop page of Artificial Analysis and the LiteRT-LM files of the two accounts that publish them on the Hub.
A model is added when its name and its maker are on one of the pages (or --named names it), a LiteRT-LM file names it as its one base model,
its 4-bit files are no larger than --largest, and its licence is plain: a standard Apache-2.0 or MIT text in its repository,
or a README that plainly says Apache-2.0, MIT or OpenMDW 1.1. next/add.py then finds its files for every runtime and writes its nightly rows.
Every other model of the pages that has a LiteRT-LM file is named with the reason. When a page or the list of files on the Hub cannot be read, nothing is added. The exit code is then 1,
and also when the network failed under one of the models: the next run reads it again.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "next"), str(ROOT / "scripts")]
import model_files          # noqa: E402
import model_list           # noqa: E402
import public_files         # noqa: E402
import read_lists           # noqa: E402

SITE = "https://artificialanalysis.ai/hardware-inference-stack/"
PAGES = {"phone": ("mobile-phones", 20), "desktop": ("laptops-workstations", 8)}    # page, fewest models to believe it
KINDS = ("litertlm", "gguf", "mlx")      # the files that are compared
TRIES = 30      # models read in one run, so that a row of refused ones ends
# The Hub account of each maker as the pages write it, read by a person. A maker that is not here brings no model in:
# the output says so, and a person adds the line.
MAKERS = {"AI9Stars": "ai9stars", "Alibaba": "Qwen", "Allen Institute for AI": "allenai", "Google": "google",
          "IBM": "ibm-granite", "InclusionAI": "inclusionAI", "Institute of Foundation Models": "IFM",
          "Liquid AI": "LiquidAI", "Mistral": "mistralai", "NVIDIA": "nvidia", "Nanbeige": "Nanbeige",
          "OpenBMB": "openbmb", "Ornith AI": "ornith-ai", "Prism ML": "prism-ml",
          "TII UAE": "tiiuae", "Thinking Machines": "thinkingmachines", "Xiaomi": "XiaomiMiMo", "Z.ai": "zai-org"}


def key(s):
    return re.sub(r"[^a-z0-9.]", "", s.lower())  # the point stays: 1.7B is not 17B


def models_of(html, fewest):
    """[(maker, name without its bracketed part, parameters in billions or None)] of a page's model table."""
    parts = re.findall(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)', html)
    text = "".join(json.loads('"' + x + '"') for x in parts)
    at = text.find('"models":[')
    if at < 0:
        raise ValueError("no model table on the page")
    out = {(m.get("creatorName") or (m.get("creator") or {}).get("name"), re.sub(r"\s*\(.*\)$", "", m["name"]),
            m.get("parametersB")) for m in json.JSONDecoder().raw_decode(text[at + 9:])[0]}
    if len(out) < fewest or not all(maker for maker, _, _ in out):
        raise ValueError(f"{len(out)} models on the page, or one without its maker")
    return sorted(out, key=str)


def forms_of(base):
    forms = {base.split("/")[1]}
    for _ in range(4):
        forms |= {re.sub(p, "", x, flags=re.I) for x in forms
                  for p in (r"^NVIDIA-", r"-BF16$", r"-(it|instruct|chat)$", r"-\d{4}$", r"-(int4|fp8)$")}
    return forms


def written(base, listed):
    """The name the page shows. The repo's own, unless it begins with a small letter: then word for word as the maker's listed models
    are written (granite-4.2-3b is Granite 4.2 3B), or None where they do not show it. listed = [(name, base)]."""
    own, words, short = base.split("/")[1], {}, False
    if own[0].isupper():
        return own
    bare = lambda x: re.sub(r"(?i)-it$", "", x)     # gemma-4-12B-it is Gemma 4 12B
    for name, b in listed:
        shown = re.split("[ -]", name)
        for theirs in {b.split("/")[1], bare(b.split("/")[1])}:
            if b.split("/")[0].lower() == base.split("/")[0].lower() and name[0].isupper() and theirs.lower().split("-") == [x.lower() for x in shown]:
                words.update(zip(theirs.lower().split("-"), shown))
                short |= theirs != b.split("/")[1]
    out = [words.get(x.lower()) or (x.upper() if re.fullmatch(r"(\d+(\.\d+)?[bm]|a\d+b)", x, re.I) else x if re.fullmatch(r"[\d.]+", x) else "")
           for x in (bare(own) if short else own).split("-")]
    return " ".join(out) if all(out) and out[0][0].isupper() else None


def named(base, models):
    """The makers of the page's models that carry this repo's name, once its maker, tuning, date and format words are off.
    A page name without its size counts only when the page's own parameter count is within 10 % of the repo's size."""
    forms = forms_of(base)
    out = set()
    for maker, name, params in models:
        for x in forms:
            size = re.search(r"-(\d+(?:\.\d+)?)B(-A\d+(?:\.\d+)?B)?$", x, re.I)
            if key(name) == key(x) or (size and params and key(name) == key(x[:size.start()])
                                       and abs(float(size[1]) - params) <= 0.1 * params):
                out.add(maker)
    return out


def on_page(base, models):
    return any(MAKERS.get(x, "").lower() == base.split("/")[0].lower() for x in named(base, models))


def readme_licence(text, tag, base=None):
    """The words by which the README's own body puts the model under Apache-2.0, MIT or OpenMDW 1.1, or None: a person reads it.
    A sentence on the model, or a line "License: ...", standing alone on its line. The card's tag must say the same, and
    alone it is never enough. A licence section with anything else in it, a second licence or a limit of use: None."""
    text = re.sub("[\u2010\u2011]", "-", text.replace("\r\n", "\n"))  # some cards write non-commercial with one of these
    front = re.match(r"(?s)\A---\n.*?\n---\n", text)
    called = re.search(r"(?m)^license_name: *[\"']?([\w.-]+)[\"']? *$", front[0]) if front else None
    text = text[front.end():] if front else text
    text = re.sub(r"(?s)<!--.*?(?:-->|\Z)|^(```|~~~).*?(?:^\1|\Z)", "", text, flags=re.M)
    if re.search(r"(?i)non[- ]?commercial|not for commercial|research (?:use only|only|purposes?)|use restrictions?|"
                 r"(?:acceptable|prohibited)[- ]use|cc[- ]by[- ]nc",
                 re.sub(r"(?m)(?:^|(?<=[.!?] ))This model is ready for commercial or non-commercial use\.(?=\s|\Z)", "", text)):  # this whole sentence is no limit
        return None
    shown = re.sub(r"\*\*|__|</?[a-z][^>]*>", "", re.sub(r"\[([^\]\[]*)\]\([^)\s]*\)", r"\1", text))
    one = r"(?:(?P<apache>apache[- ](?:licen[cs]e,? ?)?(?:version )?2\.0)|(?P<mit>mit))(?: licen[cs]e)?\.?"
    whose = (r"(?:this|the) (?:model|repository|repo|project|model weights|weights)"
             r"(?: and (?:its weights|(?:the )?[\w.-]+ model weights))?")
    says = rf"(?i){whose} (?:is|are) (?:released |licensed |distributed |available |provided )?under (?:the )?{one}"
    # inside the licence section a sentence may call the model by its name
    its = rf"(?i)the (?P<name>[\w. -]+?) model(?: weights)?(?: and code)? (?:is|are) (?:released|licensed) under (?:the )?{one}"
    field = rf"(?i)licen[cs]e *[:|] *{one}"
    openmdw = (r"(?:Governing (?:Download )?Terms: )?(Use of this model is governed by the OpenMDW"
               r"(?:-1\.1 model license| License Agreement, version 1\.1))\.?")
    linked = re.search(r"governed by the \[OpenMDW[^\]]*\]\(https://(?:openmdw\.ai/license/1-1/?|(?:github\.com/OpenMDW/OpenMDW/blob|"
                       r"raw\.githubusercontent\.com/OpenMDW/OpenMDW)/[\w./-]*1\.1/LICENSE\.OpenMDW-1\.1)\)", text)
    read_before = bool(linked and called and called[1].lower() == "openmdw-1.1")
    def whole(name):  # 5_5 in a repo's name is 5.5 in a sentence
        return key(re.sub(r"(?<=\d)_(?=\d)", ".", re.sub(r"(?i)-BF16$", "", name)))

    found, own = [], 0  # own = inside a licence section, where the bare name is a statement too
    for line in shown.split("\n"):
        if head := re.match(r"#{1,6}[ \t]+(.*)", line):
            level = len(line) - len(line.lstrip("#"))
            if own and level > own:  # a part of the licence section with a heading of its own: a person reads it
                return None
            own = level * bool(re.fullmatch(r"(?i)[\W\d]*licen[cs]e(?:/terms of use)?[\W\d]*", head[1]))
            if not own and re.search(r"(?i)licen[cs]e|\bterms\b|restrictions?\b", head[1]) and not re.search(r"(?i)citation", head[1]):
                return None
            continue
        line = re.sub(r"^[-*|] +| *\|$", "", line.strip()).strip()
        by_name = own and base and re.fullmatch(its, line)
        if by_name and whole(by_name["name"]) != whole(base.split("/")[1]):
            by_name = None
        m = by_name or re.fullmatch(says, line) or re.fullmatch(field, line) or (own and re.fullmatch("(?i)" + one, line))
        if x := own and read_before and re.fullmatch(openmdw, line):
            found.append(("other", x[1]))  # the Hub's tag of a card with this licence
        elif m:
            found.append(("apache-2.0" if m["apache"] else "mit", line))
        elif own and line:
            return None
    return found[0][1] if found and {kind for kind, _ in found} == {tag} else None

def read_pages():
    out = {}
    for where, (page, fewest) in PAGES.items():
        request = urllib.request.Request(SITE + page, headers={"User-Agent": "edge-llm-bench/1.0"})
        with urllib.request.urlopen(request, timeout=60) as answer:
            out[where] = models_of(answer.read().decode("utf-8", "replace"), fewest)
    return out


def conversions():
    """[(repository, the one base its card names or None, whether it takes text, its last day)] of the LiteRT-LM files on the Hub."""
    fields = "".join(f"&expand[]={x}" for x in ("tags", "siblings", "pipeline_tag", "lastModified"))
    out = []
    for author in model_files.LITERT_ORGS:
        for info in model_list.model_bits.hub_pages(f"models?author={author}&limit=1000{fields}"):
            if not model_files.litert_files(x["rfilename"] for x in info["siblings"]) or public_files.test_file(info["id"]):
                continue
            bases = [t.split(":", 1)[1] for t in info.get("tags", []) if re.fullmatch(r"base_model:[^:]+/[^:]+", t)]
            out.append((info["id"], bases[0] if len(bases) == 1 else None,
                        info.get("pipeline_tag") in ("text-generation", "image-text-to-text"), (info.get("lastModified") or "")[:10]))
    return out


def wanted(lists, tracked, pages, found, asked, passed, left):
    """[(base, where its name stands, the repositories whose card names it)], the newest files first. left gets every other one with its reason."""
    skip = {k.lower(): v for k, v in tracked["intake_skip"].items()}
    retired = [m["base"] for m in tracked["models"] if m.get("retired")]
    names = {x.lower() for x in asked}
    queue = {}
    for repo, base, text, day in found:
        if base is None:
            if any(named(re.sub(r"(-litert(-lm)?)+$", "", repo, flags=re.I), models) for models in pages.values()):
                left[repo] = "its card names no single base model"
            continue
        low = base.lower()
        why = [where for where, models in pages.items() if on_page(base, models)] + ["named"] * (low in names)
        makers = set().union(*(named(base, models) for models in pages.values()))
        if lists.model_of(base) or not why and not makers:
            continue
        if {low, low.split("/")[0], repo.lower(), *(x.lower() for x in makers)} & passed:
            left[base] = "in the list of names to leave out"
        elif not text:
            left[base] = "its LiteRT-LM file is not a text model's"
        elif low in skip or model_list.BASE_NAME.search(base):
            left[base] = skip.get(low) or "a base checkpoint, no chat to check"
        elif low in {x.lower() for x in retired} or any(model_files.own_name("litert-lm", repo, x) for x in retired):
            left[base] = "a retired model"
        elif not why and makers - set(MAKERS):
            left[base] = f"the page's maker {min(makers - set(MAKERS))} has no Hub account in MAKERS. Add it there after a look at the account"
        elif not why:
            left[base] = "the name of a page's model under another account"
        else:
            one = queue.setdefault(low, [base, why, [], ""])
            one[2].append(repo)
            one[3] = max(one[3], day)
    for one in queue.values():
        left.pop(one[0], None)      # another repository's card brought it in
    have = {base.lower() for _, base, _, _ in found if base}
    for x in asked:
        if x.lower() not in have and not lists.model_of(x):
            left[x] = "named, and no LiteRT-LM file has a card that names it"
    return [one[:3] for one in sorted(queue.values(), key=lambda x: (x[3], x[0]), reverse=True)]


def only_code(licence):
    """Whether everything the list took for a licence text by its name is a program, as example_usage.py is. Its fields stay as
    they are: the list compares them at each later reading."""
    texts = licence.get("texts") or {}
    return bool(texts) and all(re.search(r"\.(py|sh|js)$", x, re.I) and not re.search(r"(?i)licen|terms|polic|eula|agreement|restrict|copy", x)
                               for x in texts)


def licence_fault(info):
    """Why a person has to read the licence of this model first, or None."""
    base, hub = info["id"], model_list.model_bits
    licence = model_list.read_licence(base, "now", info)
    if licence.get("file") and not only_code(licence):
        # The text can be the licence of the code alone. The card's own word has to agree.
        plain = model_list.licence_ok(dict(licence=licence)) and licence["tag"] in model_list.STANDARD_LICENCES
        return None if plain else f"its licence waits for a person's reading ({licence['file']}, card: {licence['tag']})"
    with hub.open_hub(f"{hub.HUB}/{base}/resolve/{info['sha']}/README.md") as answer:
        text = answer.read().decode("utf-8", "replace")
    if not readme_licence(text, licence.get("tag"), base):
        return "no licence file, and its README does not plainly name Apache-2.0, MIT or OpenMDW 1.1. A person decides"


def four_bit_bytes(files):
    """The largest, over the kinds, of the smallest 4-bit file. Half an 8-bit file where a kind has no 4-bit one."""
    out = {}
    for f in files:
        size = f["bytes"] / (2 if f["facts"]["bits"] == "8" else 1)
        out[f["kind"]] = min(size, out.get(f["kind"], size))
    return max(out.values(), default=0)


def rows_of(base, label, seconds):
    """What next/add.py writes for this model, in an empty folder of its own: [(list, line)]. Raises ValueError with its words."""
    with tempfile.TemporaryDirectory() as mine:
        try:
            r = subprocess.run([sys.executable, "-B", str(ROOT / "next/add.py"), "model", base, "--label", label, "--only", *KINDS], cwd=ROOT,
                               env={**os.environ, "BENCH_MINE": mine}, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=seconds)
        except subprocess.TimeoutExpired:
            raise ValueError(f"its files were not read within {seconds} s") from None
        if r.returncode:
            raise ValueError("next/add.py did not take it: " + " ".join((r.stderr.strip() or r.stdout.strip()).splitlines()[-2:])[:400])
        out = []
        for name in ("models", "files", "nights"):
            path = Path(mine, name + ".jsonl")
            out += [(name, json.loads(x)) for x in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
        return out


def read_one(lists, base, passed, largest, seconds):
    """(the lines of this model, None) or (None, why it stays out)."""
    info = model_list.model_bits.hub_json(f"models/{base}")
    if lists.model_of(info["id"]):
        return None, f"the Hub calls it {info['id']}, which is listed"
    if info["id"].lower() != base.lower():      # what is left out, and whose account it is, was asked of the old name
        return None, f"the Hub calls it {info['id']} now. A person looks at the new name"
    base = info["id"]
    label = written(base, [(m["label"], m["base"]) for m in lists["models"].values() if m.get("base")])
    if not label:
        return None, f"its name begins with a small letter, and no listed model of its maker shows how to write it. Add it with python3 next/add.py model {base} --label NAME"
    if fault := licence_fault(info):
        return None, fault
    rows = rows_of(base, label, seconds)
    # add.py takes the parent of a repository that is a quantized copy. Only the licence of `base` was read here.
    if (said := [row.get("base") for name, row in rows if name == "models"]) != [base]:
        return None, f"next/add.py counts its files to {said[0] if said else 'a model that is listed'}, and the licence of that one was not read"
    files = [row for name, row in rows if name == "files"]
    repos = [f["from"].removeprefix("hf:").split("/")[:2] for f in files]
    if out := sorted("/".join(x) for x in repos if {x[0].lower(), "/".join(x).lower()} & passed):
        return None, f"one of its files is of {out[0]}, which is in the list of names to leave out"
    if not any(f["kind"] == "litertlm" for f in files):
        return None, "no LiteRT-LM file of it holds 4 or 8 bits"
    if (size := four_bit_bytes(files)) > largest * 1e9:
        return None, f"its 4-bit file has {size / 1e9:.0f} GB, over {largest:g} GB"
    return rows, None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    parser.add_argument("--shared", action="store_true", help="add to next/lists instead of your own mine/lists")
    parser.add_argument("--dry-run", action="store_true", help="find and check, write nothing")
    parser.add_argument("--named", nargs="+", default=[], metavar="ORG/NAME", help="models to take although no page names them")
    parser.add_argument("--leave-out", type=Path, metavar="FILE", help="names to leave out, one a line: ORG/NAME, an account or a maker")
    parser.add_argument("--most", type=int, default=5, help="models to add in one run (default: 5)")
    parser.add_argument("--largest", type=float, default=24, metavar="GB", help="largest 4-bit file (default: 24)")
    parser.add_argument("--seconds", type=int, default=900, help="for the files of one model (default: 900)")
    a = parser.parse_args(argv)
    left, added, failed = {}, 0, False
    try:
        passed = {x.strip().lower() for x in a.leave_out.read_text(encoding="utf-8").splitlines() if x.strip()} if a.leave_out else set()
        folder = ROOT / "next/lists" if a.shared else read_lists._mine()
        again = lambda: read_lists.read(folder) if a.shared else read_lists.read()
        lists = again()
        queue = wanted(lists, model_list.load(), read_pages(), conversions(), a.named, passed, left)
    except (OSError, ValueError, KeyError) as error:
        print(f"Nothing added. {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    for n, (base, why, repos) in enumerate(queue):
        if added == a.most or n >= TRIES:
            left[base] = "waits for the next run"
            continue
        print(f"Reading {base} ...", file=sys.stderr, flush=True)
        try:
            rows, fault = read_one(lists, base, passed, a.largest, a.seconds)
            if fault:
                left[base] = fault
                continue
            if not a.dry_run:
                read_lists.add_lines(folder, rows)
                lists = again()
        except Exception as error:      # whatever one model does, the others are still read
            left[base] = f"{type(error).__name__}: {error}"[:500]
            failed |= isinstance(error, OSError) and getattr(error, "code", None) not in (401, 403, 404) or "Check Hub access and retry" in str(error)
            continue
        added += 1
        said = ", ".join(f"{f['kind']} {f['facts']['bits']} bit" for name, f in rows if name == "files")
        print(f"{base}: {'would be added' if a.dry_run else 'added'} ({', '.join(why)}): {said}; {sum(name == 'nights' for name, _ in rows)} nightly rows")
    for base, why in sorted(left.items()):
        print(f"{base}: left out. {why}")
    if not added:
        print("No new model.")
    elif not a.dry_run:
        print("python3 next/week.py --dry-run")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
