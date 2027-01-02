"""Add one thing to the benchmark lists and print the next command."""
import argparse
import csv
import difflib
import json
import os
import re
import sys
from collections import Counter, defaultdict
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory

import read_lists
from engines import join

HERE = Path(__file__).resolve().parent
SHARED = HERE / "lists"
ADD = "python3 next/add.py"

def stop(message, end=2):
    """Exit with 2 for an input error or 3 for incomplete file metadata. An interrupted command can exit with 130."""
    print(message, file=sys.stderr)
    sys.exit(end)

class Parser(argparse.ArgumentParser):
    def error(self, message):
        stop(f"next/add.py:1 {message}\n{self.prog} --help")

def arguments():
    parser = Parser(prog=ADD, description=__doc__, epilog=f'Example: {ADD} file model.gguf --model example')
    commands = parser.add_subparsers(dest="command", required=True)

    def options(name, description, example):
        p = commands.add_parser(name, allow_abbrev=False, help=description, epilog=f"Example: {ADD} {name} {example}")
        if name != "list":
            p.add_argument("--shared", action="store_true", help="edit next/lists instead of your own mine/lists")
            p.add_argument("--dry-run", action="store_true", help="preview the change without saving it")
        return p

    def named(name, description, example):
        p = options(name, description, example)
        p.add_argument("id", help="short name to use in commands")
        p.add_argument("--label", help="table name (default: the id)")
        return p

    nights = options("nights", "add nightly rows for a listed model", "qwen3-0.6b")
    nights.add_argument("id", metavar="MODEL_ID", help="model id in the lists")
    model = options("model", "find Hub files or name a local model", 'example --label "Example 2B"')
    model.add_argument("base", help="ORG/NAME on the Hub or a local model id with --label")
    model.add_argument("--id", help="model id (default: existing id or lower-case model name)")
    model.add_argument("--label", help="table name (default: Hub name or current label)")
    model.add_argument("--thinks", choices=("on", "off"), help="whether it thinks first when nobody says anything (default: nobody has looked)")
    model.add_argument("--say", action="append", default=[], metavar="on|off|RUNTIME=on",
                       help="what every runtime is told about thinking, or one of them, as often as needed (default: nothing)")
    model.add_argument("--only", nargs="+", metavar="KIND", help="keep only these file kinds (default: all)")
    model.add_argument("--take", nargs="+", type=int, default=[], metavar="N", help="also take numbered alternatives (default: none)")
    model.add_argument("--all", action="store_true", help="show every alternative and all that was left out (default: the first of each kind)")
    assignments = dict(metavar="NAME=VALUE", nargs="+", action="extend")
    file = options("file", "add or refresh a file or folder", "model.gguf --model example")
    file.add_argument("source", help="local path or hf:ORG/REPO/PATH")
    file.add_argument("--model", help="model id (default: read from the file if possible)")
    file.add_argument("--id", help="file id (default: old id or generated from model, kind and file name)")
    file.add_argument("--fact", default=[], help="extra conditions (default: only those read)", **assignments)
    file.add_argument("--first", action="store_true", help="put it before the model's other files of its kind (a run that names no file takes the first)")
    file.add_argument("--first-on", nargs="+", action="extend", default=[], metavar="MACHINE/PROCESSOR",
                      help="where a run that names no file takes this one, such as kind:Mac/gpu, desk or */cpu. Every file that names a "
                           "place is measured there. Where none does, the first file without a place is (default: no place)")
    file.add_argument("--beside-on", nargs="+", action="extend", default=[], metavar="MACHINE/PROCESSOR",
                      help="where a run that names no file takes this one as well, in turns with the one that goes first there (default: no place)")
    file.add_argument("--made-for", nargs="+", action="extend", default=[], metavar="MACHINE/PROCESSOR",
                      help="the places that the file's own page names it for, such as /gpu or kind:Android/gpu. A run that names no file "
                           "does not take it on another processor (default: nobody has read the page)")
    file.add_argument("--with", dest="extras", default=[], help="companion paths such as draft=small.gguf (default: none)", **assignments)
    column = options("column", "name a comparison column", '"16 bit" --fact bits=16')
    column.add_argument("label", help="table heading")
    column.add_argument("--id", help="column id (default: derived from the heading)")
    column.add_argument("--fact", required=True, help="required conditions other than usual values", **assignments)
    runtime = options("runtime", "add an engine from JSON", "engine.json").add_mutually_exclusive_group(required=True)
    runtime.add_argument("entry", nargs="?", help="JSON file or - for standard input")
    runtime.add_argument("--example", action="store_true", help="print a sample entry instead of importing one")
    show = options("list", "show entries and their owners", "files --mine")
    show.add_argument("name", nargs="?", help="list name (default: all lists)")
    show.add_argument("--mine", action="store_true", help="show only your entries (default: include shared)")
    remove = options("remove", "undo an entry or hide a shared one", "machines desk")
    remove.add_argument("name", help="list name")
    choice = remove.add_mutually_exclusive_group(required=True)
    choice.add_argument("id", nargs="?", help="entry to remove")
    choice.add_argument("--line", type=int, help="remove a faulty line by number (from 1) instead of id")
    fact = named("fact", "name a condition", 'cache --usual auto --words "cache {value}"')
    fact.add_argument("--usual", help="the value of every result that does not tell it, left out of headings")
    fact.add_argument("--words", help="heading template (default: {label} {value})")
    fact.add_argument("--beside", action="store_true", help="record beside the result (default: separate columns, which needs --usual)")
    machine = named("machine", "name a computer", "desk --threads 4")
    machine.add_argument("--also", nargs="+", action="extend", default=[], help="other names for this computer")
    machine.add_argument("--launches", type=int, help="starts per row (default: 3)")
    machine.add_argument("--replies", type=int, help="replies per start where supported (default: 5 on a computer, 2 on a phone)")
    machine.add_argument("--threads", type=int, help="worker threads (default: engine choice or core count)")
    machine.add_argument("--before", nargs="+", help="words before each command (default: none)")
    line = options("line", "add a line to any list", 'widths \'{"machine":"*","processor":"cpu","measure":"decode_tps","task":"*","percent":5}\'')
    line.add_argument("name", help="list name, as next/lists/README.md describes them")
    line.add_argument("entry", help="the line, a JSON object")
    commands.add_parser("check", allow_abbrev=False, help="say what is wrong in the lists and what is compared with nothing",
                        epilog=f"Example: {ADD} check")
    task = named("task", "save a question", "chat --prompt question.txt")
    task.add_argument("--prompt", required=True, help="required path to a UTF-8 question")
    task.add_argument("--tokens", type=int, default=128, help="reply budget in tokens (default: 128)")
    return parser.parse_args()

def example():
    print(json.dumps({"id": "example-engine", "label": "Example engine", "kinds": ["gguf"],
                      "releases": "github:ORG/example-engine",
                      "programs": {"linux-x64": {"archive": "example-{release}.zip", "program": "bin/example-engine"},
                                   "mac-arm64": {"program": "/usr/local/bin/example-engine"}},
                      "run": ["{program}", "-m", "{file}", "-f", "{prompt_file}", "-n", "{tokens}"],
                      "processors": {"cpu": [], "gpu": {"add": ["--gpu"], "proof": "on GPU"}},
                      "reads": {"decode_tps": "reply eval time .*[(]([0-9.]+) tokens", "reply": "stdout"}}, indent=2))
    print("""Choose an id, a table label and the file kinds your engine reads.
In programs, give the archive from releases and the program inside it, leaving out any single top folder.
For a local program, give its full path on this computer and omit archive and releases.
Give command words in run and capture the speed and reply in reads.
Under processors, use proof to match words that confirm the GPU ran.
Add "warm_up": true only if the program runs a warm-up before replying.""", file=sys.stderr)

def pairs(field, items):
    result = {}
    for item in items:
        key, _, value = item.partition("=")
        if not key.strip() or not value.strip() or key in result:
            sample = "draft=small.gguf" if field == "--with" else "cache=8bit"
            raise ValueError(f"{field} {item!r} needs a unique name and a value, like {field} {sample}")
        result[key] = value
    return result

def place(flag, text):
    """kind:Mac/gpu -> {"machine": "kind:Mac", "processor": "gpu"}. What is left out or * may be anything, and * alone is every place."""
    machine, _, processor = text.partition("/")
    if not (machine or processor):
        raise ValueError(f"{flag} {text!r} names no place. Try {flag} kind:Mac/gpu")
    return {k: v for k, v in (("machine", machine), ("processor", processor)) if v not in ("", "*")} or {"machine": "*"}

def same_lists(a):
    """What a proposed command needs to write into the same lists as this one."""
    return " --shared" if getattr(a, "shared", False) else ""

def same_words(a):
    """What else a command for a file asked for."""
    lists = ("--id", [a.id] if a.id else []), ("--with", a.extras), ("--fact", a.fact), ("--first-on", a.first_on), ("--beside-on", a.beside_on), ("--made-for", a.made_for)
    return [word for flag, words in lists if words for word in (flag, *words)] + [f for f, on in (("--first", a.first), ("--dry-run", a.dry_run)) if on]

def linked(file, model, override=None):
    key = file.get("id") or f"{model}/{file['kind']}/{Path(file['from']).stem}"
    prefix = str(file.get("model")) + "/"
    key = model + "/" + key[len(prefix):] if key.startswith(prefix) else key
    return dict(file, id=override or key, model=model)

def in_the_shared_list(row, places):
    return ValueError(f"{row['id']} stands in the shared list. Name it with --file, or give it a line of your own:\n"
                      f"{ADD} line files {join([json.dumps(dict(row, **places), ensure_ascii=False)])}")

def replacement(folder, lists, name, key, row, dry):
    at = lists.where(name, key)
    old = lists[name][key]
    changed = sorted(k for k in old.keys() | row.keys() if k not in old or k not in row or old[k] != row[k])
    if "facts" in changed:
        names = old.get("facts", {}).keys() | row.get("facts", {}).keys()
        changed.remove("facts")
        changed.extend("facts." + k for k in sorted(names) if old.get("facts", {}).get(k) != row.get("facts", {}).get(k))
        changed.sort()
    if not changed:
        print(f"{at}: Nothing changed.")
    elif dry:
        print(f"{at}: Would change {', '.join(changed)}. Nothing written.")
    else:
        path, n = at.rsplit(":", 1)
        path, i = Path(path), int(n) - 1
        with read_lists._locked(folder, name) as folders:
            now = read_lists.read(*folders, broken="keep")      # as it was read before: a line that stands without a wrong field too
            if now.get(name, {}).get(key) != old or now.where(name, key) != at:
                raise ValueError(f"{at}: The list changed. Try again.")
            lines = path.read_bytes().splitlines(keepends=True)
            ending = lines[i][len(lines[i].rstrip(b"\r\n")):]
            lines[i] = json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + ending
            data = b"".join(lines)
            checked = read_lists.read(*folders, _changes={path: data})
            if new := set(checked.faults) - set(lists.faults):
                raise ValueError(min(new))
            read_lists._replace(path, data)
        print(f"{at}: Changed {', '.join(changed)}.")

def thinking(a, lists, old):
    """The field `thinking` of a model's line: what it was, with what this command names changed."""
    field, each = dict(old), {}
    for text in a.say:
        name, sign, word = text.rpartition("=")
        if word not in ("on", "off") or sign and not name:
            raise ValueError(f"--say {text!r}: give on, off or RUNTIME=on")
        if name and name not in lists.get("runtimes", {}):
            near = difflib.get_close_matches(name, lists.get("runtimes", {}), 1, cutoff=0)
            raise ValueError(f"No runtime {name}.{f' Did you mean {near[0]}?' if near else ''}")
        each[name] = word == "on"
    if "" in each and len(a.say) > 1:
        raise ValueError("Use --say once for every runtime, or by name for some of them, not both")
    if a.thinks:
        field["itself"] = a.thinks == "on"
    if each:
        before = field.get("say")
        if "" not in each and isinstance(before, bool):
            print(f"Until now every runtime was told {'on' if before else 'off'}. Now only {', '.join(each)} is told something.")
        field["say"] = each[""] if "" in each else {**(before if isinstance(before, dict) else {}), **each}
    return field

def discover(a, lists, folder):
    from find_files import SWITCH, describe, find
    models = lists.get("models", {})
    rows = []
    def remind(key, note):
        model = models.get(key) or rows[0][1]
        if SWITCH in note and "thinking" not in model:
            words = join([key, "--label", model["label"]])
            print(f"{key} follows its template. Record the default (use off if it starts without thinking) with {ADD} model {words}{same_lists(a)} --thinks on")
    def changed(key, **fields):
        """The line of a listed model with what this command says of it."""
        old = models[key]
        field = thinking(a, lists, old.get("thinking", {}))
        return {**old, **fields, **({"thinking": field} if field else {})}
    if a.command == "model":
        local = "/" not in a.base and "\\" not in a.base and not Path(a.base).exists()
        if a.label and (a.base in models or local):
            key = a.id or a.base
            if key in models:
                at, asks = lists.where("models", key), a.thinks or a.say
                if own(folder, at) and (asks or folder != SHARED):
                    return replacement(folder, lists, "models", key, changed(key, **({} if folder == SHARED else {"label": a.label})), a.dry_run)
                if asks:        # a line of one's own over the shared one
                    return [("models", changed(key, label=a.label))]
                return print(f"{at}: {key} is already listed. Nothing written.")
            field = thinking(a, lists, {})
            return [("models", dict(id=key, label=a.label, **({"thinking": field} if field else {})))]
        if not re.fullmatch(r"[^/\s]+/[^/\s]+", a.base) or Path(a.base).exists():
            raise ValueError("model needs ORG/NAME or ID --label NAME. For a path use file PATH --model ID")
        print(f"Looking through the files of {a.base} on Hugging Face. This takes a minute or two.", file=sys.stderr, flush=True)
        def known(mark):
            """A shared line spares the reading of its file. One's own can be a draft that was listed like a model."""
            line = lists.file_of(mark)
            return None if line and own(read_lists._mine(), lists.where("files", line["id"])) else line
        found = find(a.base, publishers=tuple(lists.get("publishers", {})), known=known)
        retry = ADD + " " + join([word for word in sys.argv[1:] if word != "--dry-run"])
        if not (model := found.model_entry):
            stop((" ".join(found.left_out) or f"No model at {a.base}") + "\n" + retry)
        base = model.get("base", a.base)
        existing = lists.model_of(base)
        key = a.id or existing or model["id"]
        others = [f for f in found.others if not a.only or f["kind"] in a.only]
        if a.take and not a.only and len({f["kind"] for f in others}) > 1:
            raise ValueError(f"Name the kind too. Try --only {others[0]['kind']} --take {a.take[0]}")
        if any(n < 1 or n > len(others) for n in a.take):
            raise ValueError(f"--take needs a number from the {len(others)} other files")
        files, shown, more = list(found.taken), Counter(), Counter()
        for index, other in enumerate(others, 1):
            kind = other["kind"]
            shown[kind] += 1
            n = index if a.only else shown[kind]
            if n in a.take:
                # The search leaves many files unread. What is taken is read.
                if not other.get("facts", {}).get("bits"):
                    row, note = describe(other["from"])
                    other = dict(row, note=note)
                files.append(other)
                if not a.all:
                    continue
            if shown[kind] > 3 and not a.all:
                more[kind] += 1
            elif listed := lists.file_of(other.get("mark") or "") or next((f for f in lists.get("files", {}).values() if f["from"] == other["from"]), None):
                print(f"{n}  {other['kind']}  {other['from']}\nListed as {listed['id']}")
            else:
                choice = join([a.base, "--id", key, "--only", *(a.only or [kind]), "--take", str(n)]) + same_lists(a)
                print(f"{n}  {other['kind']}  {other['from']}\n{ADD} model {choice}")
        if more:
            kinds = ", ".join(f"{n} {kind}" for kind, n in more.items())
            print(f"{sum(more.values())} more files{f' ({kinds})' if len(more) > 1 else ''}. Show them with --all.")
        reasons = Counter()
        for reason in found.left_out:
            if a.all or ":1: " in reason:       # a fault of one place is told whole
                print("Left out", reason)
            else:
                _, n, why = re.match(r"(.*?: )?(\d+ )?([^(]*)", reason).groups()
                reasons[why.strip()] += int(n or 1)
        if reasons:
            print(f"Left out: {', '.join(f'{why} ({n})' for why, n in reasons.most_common())}. Name them with --all.")
        if key in models and base not in (models[key].get("base", base), *models[key].get("also", [])):
            raise ValueError(f"--id {key} belongs to {models[key]['base']}. Pick another id.")
        if key not in models:
            field = thinking(a, lists, {})
            rows.append(("models", dict(model, id=key, label=a.label or model["label"], **({"thinking": field} if field else {}))))
        elif a.thinks or a.say:
            raise ValueError(f"{key} is already listed. Say this of it alone: {ADD} model {join([key, '--label', models[key]['label']])}{same_lists(a)}"
                             f"{f' --thinks {a.thinks}' if a.thinks else ''}{''.join(' --say ' + join([text]) for text in a.say)}")
        files = [f for f in files if not a.only or f["kind"] in a.only]
        if a.only and "onnx" in a.only and not any(f["kind"] == "onnx" for f in files):
            unread = next((f["note"] for f in others if f["kind"] == "onnx" and f.get("note")), "")
            print(f"No ONNX folder for {a.base} can be taken by itself. {unread}" if unread else f"No ONNX Runtime GenAI folder found for {a.base}.")
        problems = [f"Not read: {reason} The same command reads it again.\n{retry}"
                    for reason in found.left_out if reason.endswith("Check Hub access and retry.")]
        for f in files:
            if not f.get("facts", {}).get("bits"):
                why = f.get("note") or "No width was read."
                reason = why if f["from"] in why else f"{f['from']}: {why}"
                command = retry if folder == SHARED else f"{ADD} file {join([f['from'], '--model', key])}"
                problems.append(f"Not read: {reason}\n{command}")
        a.unread = "\n".join(problems)
        if a.unread and folder == SHARED:
            stop("Nothing was written to the shared list.\n" + a.unread)
        remind(key, " ".join(f.get("note", "") for f in files))
        rows.extend(("files", linked(f, key)) for f in files)
        return rows

    extras, listed_files = pairs("--with", a.extras), lists.get("files", {})
    if a.id and "draft" in extras:
        # The file alone and the file with a draft are two choices, whatever is added first: the id of the second ends in +draft.
        name, a.id = a.id, a.id.removesuffix("+draft") + "+draft"
        alone, pair = listed_files.get(name, {}), listed_files.get(a.id, {})
        if alone and pair and name != a.id and alone["from"] != pair["from"] and not (pair.get("mark") and alone.get("mark") == pair["mark"]):
            raise ValueError(f"{a.id} is {Path(pair['from']).name}, another file. Give this pair an --id of its own")
    sources = [f for f in listed_files.values() if f["from"].rstrip("/") == a.source.rstrip("/")]
    def personal(f):
        return own(folder, lists.where("files", f["id"]))
    def listed(row):
        print(f"{lists.where('files', row['id'])}: Already listed as {row['id']}. Nothing written.")
    def move(row):
        if a.first and (at := read_lists.put_first(folder, row["id"], a.dry_run)):
            print(f"{at}: {row['id']} " + ("would come first. Nothing written." if a.dry_run else "comes first now."))
            return True
    matches = [f for f in sources if f.get("with", {}) == extras]
    old = listed_files.get(a.id) or next(filter(personal, matches), matches[0] if matches else {})
    if old and a.id and a.id != old["id"]:
        if folder == SHARED or not personal(old):
            return listed(old)
        old = {}
    places = {field: [place(flag, text) for text in said] for field, flag, said in
              (("first_on", "--first-on", a.first_on), ("beside_on", "--beside-on", a.beside_on), ("made_for", "--made-for", a.made_for)) if said}
    if a.first_on and a.first:
        raise ValueError("Use --first for every place or --first-on for some, not both")
    if old and old in sources and folder != SHARED and not personal(old):
        if places:
            raise in_the_shared_list(old, places)
        return listed(old)
    file, note = describe(a.source)
    message = note.replace(SWITCH, "").strip()
    if note and not file.get("facts", {}).get("bits"):
        if not a.source.startswith("hf:") or "file or folder not found" in note or (file["kind"] == "onnx" and not file["public"]):
            raise ValueError(note)
        if folder == SHARED:
            raise ValueError(f"{note} Nothing was written to the shared list.")
        # A digest from the Hub alone does not mean we could inspect the weights.
        if file.get("mark", "").startswith("sha256:"):
            aliases = file.get("also") or ["name:" + a.source[3:]]
            file.update(mark=aliases[0], also=aliases[1:])
        reason = note.removesuffix(". Check the path and access, then retry.").rstrip(".")
        a.unread = f"{'Would save' if a.dry_run else 'Saved'} without width and digest: {reason}. The same command reads it again."
    elif message:
        print(message)
    mark = file.get("mark")
    if old and old not in sources and (not personal(old) or not mark or mark != old.get("mark")):
        raise ValueError(f"{lists.where('files', a.id)}: id {a.id} already used. Pick another id")
    if folder != SHARED and mark:
        copies = [f for f in listed_files.values() if f.get("mark") == mark and personal(f)]
        if not a.id and not old:
            old = next((f for f in copies if f.get("with", {}) == extras), {})
        sources.extend(copies)
    same = old if old and old.get("mark") == mark else lists.file_of(mark or "")
    if folder == SHARED and not (a.extras or a.fact) and same and (same is old or not (a.id or same.get("with"))):
        if places:
            replacement(folder, lists, "files", same["id"], dict(same, **places), a.dry_run)
            if not a.first:
                return
        if not move(same):
            listed(same)
        return
    if old and a.model and (a.model if a.model in models else lists.model_of(a.model) or a.model) != old["model"]:
        raise ValueError(f"{lists.where('files', old['id'])}: {old['id']} belongs to {old['model']}, not to {a.model}. Leave out --model")
    has_it = {f["model"] for f in sources}
    key = old.get("model") or a.model or (has_it.pop() if len(has_it) == 1 else file.get("model"))
    if key and key not in models:       # a repository stands for the model that the lists have it under
        key = lists.model_of(key) or key
    if not key:
        near = difflib.get_close_matches(Path(a.source).stem.lower(), models, 4, cutoff=0)
        choice = near[0] if near else "example"
        raise ValueError(f"No model in {a.source}. Nearby ids {near}.\n{ADD} file {join([a.source, '--model', choice, *same_words(a)])}{same_lists(a)}")
    if key not in models:
        name = key.split("/")[-1]
        rows.append(("models", dict(id=name.lower(), label=name, base=key) if "/" in key else dict(id=key, label=key)))
        key = rows[0][1]["id"]
    remind(key, note)
    file = linked(file, key, a.id)
    if old:
        # Keep handwritten conditions and companions. Width belongs to the new weights.
        kept = {k: v for k, v in old.items() if k not in ("mark", "bytes", "revision", "make_up", "kind", "also")}
        if file["kind"] == "onnx" and mark != old.get("mark"):
            kept.pop("made_for", None)
        if a.id or not (old["from"].startswith(("hf:", "https:", "http:")) or Path(old["from"]).expanduser().exists()):         # or it was moved here
            kept.pop("from")
        previous = kept.pop("facts", {}).copy()
        previous.pop("bits", None)
        file["facts"] = previous | file.get("facts", {})
        if folder == SHARED:
            # Results name the old line, and so do records that know only the name. The new content gets a line of its own.
            kept = {k: v for k, v in kept.items() if k in ("with", "public", "first_on", "beside_on")}
            file["also"] = [mark for mark in file.get("also", []) if not lists.file_of(mark)]
        file.update(kept)
    file.update(places)
    if extras:
        file["with"] = file.get("with", {}) | extras
    facts = {k: {"true": True, "false": False}.get(v, v) for k, v in pairs("--fact", a.fact).items()}
    if "bits" in facts and facts["bits"] != file.get("facts", {}).get("bits"):
        raise ValueError("Bits come from the main file. Omit --fact bits.")
    if "draft" in facts:
        raise ValueError("Use --with draft=small.gguf instead of --fact draft.")
    if "draft" in file.get("with", {}):
        facts["draft"] = True
        read = kind_of_draft(file["with"]["draft"])     # also where a person says it: the draft has to be there
        said = file.setdefault("facts", {}).pop("draft_kind", None)
        if old.get("with", {}).get("draft") != file["with"]["draft"]:       # said of another draft
            said = None
        if kind := facts.get("draft_kind") or said or read:
            facts["draft_kind"] = kind
        file["id"] = file["id"].removesuffix("+draft") + "+draft"
    file["facts"] = file.get("facts", {}) | facts
    if a.first and folder != SHARED and any(f["model"] == key and f["kind"] == file["kind"] and not personal(f) for f in listed_files.values()):
        raise ValueError(f"The shared files of {key} come before your own. Leave out --first and name yours with --file")
    if old and folder != SHARED:
        file["id"] = old["id"]
        if old == file and (a.first or old["from"] != a.source):
            return None if move(file) else []
        replacement(folder, lists, "files", file["id"], file, a.dry_run)
        move(file)
        return
    return rows + [("files", file)]

def kind_of_draft(source):
    """heads = layers made for one model, which guess its next tokens. model = a smaller model. Only a GGUF file is asked.
    A draft of another kind stays without a word: told the wrong one, an engine drafts badly and says nothing."""
    from find_files import describe
    row, note = describe(source)
    if "file or folder not found" in note:
        raise ValueError(note)
    if row.get("kind") == "gguf" and re.search("draft model (beside the main file|inside)", note):
        return "heads"
    if "draft model of another kind" in note:
        return None
    if row.get("facts", {}).get("bits"):
        return "model" if row["kind"] == "gguf" else None
    if note and not source.startswith("hf:"):
        raise ValueError(note)

def untold(name, told, usual, beside):
    if not told:
        raise ValueError(f"No earlier result tells {name}, so each would leave the comparison. Say what they are with {usual}, "
                         f"or show it next to the number with {beside}")

def changes(a, lists, folder):
    if a.command == "nights":
        if a.id not in lists.get("models", {}): stop(f"No model named {a.id} in the lists.", 1)
        return list(new_nights(lists, [], a.id)), None
    if a.command == "runtime":
        from engines import faults_of
        source = sys.stdin.read() if a.entry == "-" else Path(a.entry).read_text(encoding="utf-8")
        row, notes = json.loads(source), {}
        checked = read_lists.field_notes("runtimes", row, f"{a.entry}:1", notes, source)
        faults = faults_of(checked, a.entry, source)
        for note in notes.values():
            print(note, file=sys.stderr)
        if faults:
            stop("\n".join([*faults, f"{ADD} runtime --example"]))
        return [("runtimes", row)], ["--try", row["id"]]
    if a.command == "column":
        when = pairs("--fact", a.fact)
        for name in when:
            if name not in lists.get("facts", {}):
                raise ValueError(f"Unknown fact {name}.\n{ADD} fact {join([name])} --usual VALUE")
        key = a.id or re.sub(r"[^\w.]+", "-", a.label.lower()).strip("-")
        return [("columns", dict(id=key, label=a.label, when=when))], None
    if a.command == "line":
        if a.name not in read_lists._LISTS:
            near = difflib.get_close_matches(a.name, read_lists._LISTS, 3, cutoff=0)
            raise ValueError(f"There is no list {a.name}. Try {', '.join(near)}")
        try:
            row = json.loads(a.entry)
        except ValueError as error:
            try: row = json.loads(a.entry.replace('\\"', '"'))      # PowerShell 7 hands on the backslashes that PowerShell 5 needs
            except ValueError:
                raise ValueError(f"{error}" + ("" if '"' in a.entry else '. In PowerShell, write \\" for each quote')) from None
        if a.name == "facts" and isinstance(row, dict) and row.get("id") not in lists.get("facts", {}):
            untold(row.get("id"), row.get("apart") is not True or "usual" in row, '"usual": VALUE', '"apart": false')
        return [(a.name, row)], None
    if a.command == "fact":
        untold(a.id, a.usual or a.beside, "--usual VALUE", "--beside")
    fields = ("usual", "words", "prompt", "tokens", "launches", "replies", "threads", "before")
    row = {k: v for k, v in vars(a).items() if k in fields and v is not None}
    row.update(id=a.id, label=a.label or a.id)
    run = ["--" + a.command, a.id]
    if a.command == "fact":
        row["apart"] = not a.beside
        run = ["--fact", f"{a.id}={a.usual}"] if a.usual else None
    elif a.command == "task":
        path = Path(a.prompt).expanduser().resolve()
        if not path.is_file():
            raise ValueError(f"{path}:1: --prompt file {a.prompt} does not exist. Give a UTF-8 file.")
        data = path.read_bytes()
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as error:
            line = data[:error.start].count(b"\n") + 1
            raise ValueError(f"{path}:{line}: Save the question as UTF-8 and retry.") from None
        row["prompt"] = path.relative_to(HERE.parent).as_posix() if HERE.parent in path.parents else str(path)
    for field, value in row.items():
        if type(value) is int and value < 1:
            raise ValueError(f"--{field} must be positive")
    if a.command == "machine":
        import places
        machines = lists.get("machines", {})
        owners = {name: k for k, m in machines.items() for name in (k, *m.get("also", []))}
        old = machines.get(a.id, {})
        row = old | row | {"label": a.label or old.get("label", a.id)}
        if a.also:
            for name in a.also:
                if (key := owners.get(name)) and key != a.id:
                    raise ValueError(f"{lists.where('machines', key)}: {name} already belongs to {key}")
            if old and row != old:
                raise ValueError(f"{lists.where('machines', a.id)}: keep the settings of {a.id} when adding names")
            row["also"] = list(dict.fromkeys([*old.get("also", []), *a.also]))
            if old and own(folder, lists.where("machines", a.id)):
                return replacement(folder, lists, "machines", a.id, row, a.dry_run), None
        elif (maker := places.Here().facts().get("machine")) and maker != a.id:
            key = owners.get(maker)
            if not key:
                print(f"This computer was called {maker}. To join both names, run\n{ADD} machine {join([a.id, '--also', maker])}{same_lists(a)}")
            elif key != a.id:
                print(f"{maker} already belongs to {key} at {lists.where('machines', key)}.")
    return [(a.command + "s", row)], run

def renamed(before, row):
    after = before | {"columns": before.get("columns", {}) | {row["id"]: row}}
    seen = set()
    for path in (HERE.parent / "mine/results").glob("*/*.json"):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        if not isinstance(record, dict) or not isinstance(record.get("conditions"), dict):
            continue
        args = record["conditions"], record.get("runtime"), record.get("machine")
        old, new = (read_lists.column_of(data, *args) for data in (before, after))
        if not old.listed and new.listed and old.id not in seen:
            yield f"{old.id} -> {new.id}"
            seen.add(old.id)

def check(lists):
    """The faults, and the facts that part the columns although most results do not tell them."""
    from engines import faults_of
    faults = list(lists.faults)
    for key, row in lists.get("runtimes", {}).items():
        at = lists.where("runtimes", key)
        faults += faults_of(read_lists.field_notes("runtimes", row, at, {}), at)
    print(*faults, *read_lists.mine_notes(lists), sep="\n")
    files, table = lists.get("files", {}).values(), HERE.parent / "results/summary/device-runs.csv"
    for key, fact in lists.get("facts", {}).items():
        if fact["apart"] and "usual" not in fact:
            missing = [f["id"] for f in files if key not in f.get("facts", {})]
            counts_files = len(missing) < len(files) or (key == "bits" and files)
            if counts_files:
                many = f"{len(missing)} of {len(files)} files do not tell it and are"
            elif table.exists():
                with table.open(encoding="utf-8", newline="") as stream:
                    many = f"{sum(1 for _ in csv.reader(stream)) - 1} published results do not tell it and are"
            else:
                many = "What does not tell it is"
            print(f"{lists.where('facts', key)}: {key} has no usual value. {many} compared with nothing.")
            if counts_files and missing:
                print(*missing[:10], sep="\n")
                if len(missing) > 10:
                    print(f"{len(missing) - 10} more. See all marked missing {key} with {ADD} list files")
    if faults:
        sys.exit(1)
    print("The lists are in order.")

def remove(a, folder, lists):
    if a.name == "standards":
        raise ValueError("A standard cannot be removed. Add a line for its successor.")
    if a.line is not None:
        # A broken line may have no key, or share one with an entry we must keep.
        path = folder / (a.name + ".jsonl")
        at = f"{path}:{a.line}"
        if path not in folder.glob("*.jsonl") or not any(f.startswith((at + " ", at + ":")) for f in lists.faults):
            raise ValueError(f"{at} no faulty line here.\n{ADD} list")
        if not a.dry_run:
            lines = path.read_bytes().splitlines(keepends=True)
            del lines[a.line - 1]
            with TemporaryDirectory(dir=folder) as tmp:
                (Path(tmp) / path.name).write_bytes(b"".join(lines))
                (Path(tmp) / path.name).replace(path)
    elif a.id not in lists.get(a.name, {}):
        raise ValueError(f"Missing id {a.id} in {a.name}.\n{ADD} list")
    elif not a.dry_run:
        if own(folder, lists.where(a.name, a.id)):
            read_lists.remove_line(folder, a.name, a.id)
        else:
            read_lists.add_line(folder, a.name, dict(id=a.id, out=True))
    print("Dry run. Nothing written." if a.dry_run else "Removed", a.name, a.id or a.line)

def own(folder, place):
    return folder.resolve() in Path(place.rsplit(":", 1)[0]).resolve().parents

@cache
def file_limits():
    tracked = HERE.parent / "models/tracked-models.json"
    return json.loads(tracked.read_bytes())["week"]["max_file_bytes"] if tracked.exists() else {}

def file_size(f):
    import fetch
    try: return fetch.weight_size(f)
    except (OSError, ValueError): return None

def new_nights(lists, rows, listed=None):
    """Where the files can run. Phones have a weekly limit even when none is plugged in."""
    import engines
    tasks = [k for k in ("short-chat", "long-context-1024-gen256", "native-benchmark-1024x256") if k in lists.get("tasks", {})]
    limits = file_limits()
    nights = lists.get("nights", {})
    files = [f for name, f in rows if name == "files"]
    known = lists.get("files", {}).values()
    for model in [listed] if listed else {f["model"] for f in files}:
        # A local model can acquire its first file in a separate command.
        if not listed and any(f["model"] == model for f in known): continue
        choices = [f for f in (known if listed else files) if f["model"] == model and f.get("facts", {}).get("bits") in ("4", "8")]
        if listed and not choices: stop(f"{model} has no 4 or 8 bit file.", 1)
        ways, skipped, programs = {}, set(), {}
        for f in choices:
            bits = f["facts"]["bits"]
            size = file_size(f)
            for entry in lists.runtimes_for(f):
                if entry.get("runner"): continue
                for host in entry.get("programs", {}):
                    system = host.split("-")[0]
                    if not (kind := read_lists.KINDS.get(system)): continue
                    if system in ("android", "ios") and (f.get("helper") or not 0 < (size or 0) <= limits.get(system, 0)):
                        skipped.add((kind, bits))
                        continue
                    for cpu, build in engines.ways(entry, host):
                        if read_lists.left_out(f, "", kind, cpu, entry["id"]) or engines.held(engines.on(entry, host, build), host, cpu): continue
                        ways.setdefault(kind, {}).setdefault(cpu, set()).add(bits)
                        programs.setdefault((kind, cpu), set()).add(entry["id"])
        if listed and not ways: stop(f"No machine can run a 4 or 8 bit file of {model}.", 1)
        if not tasks:
            if listed: stop("The lists have no nightly tasks.", 1)
            continue
        covered = {place for r in nights.values() if model in engines.choices(r["when"]["model"])
                   for place in engines.choices(r["machine"])}
        for kind, cpus in ways.items():
            key = f"new-{model}-{kind.lower()}"
            if key in nights or "kind:" + kind in covered: continue
            prefer = ("cpu", "gpu") if kind in ("Linux", "Android") else ("gpu", "cpu")
            processors = [p for p in prefer if p in cpus] or [next(iter(cpus))]
            cpu = processors[0]
            bits = [b for b in ("4", "8") if (kind, b) not in skipped or b in cpus[cpu]]
            when = dict(model=model, processor=cpu, task=tasks, bits=bits)
            # A program that no rule tries there would keep its first release.
            rules = nights.values()
            alone, apart = {cpu: sorted(p for p in programs[kind, cpu] if not tried(lists, rules, p, kind, cpu))}, []
            if kind == "Android":
                # One release of a program is the standard on all processors of a phone. On a further processor only a program whose releases are compared there is asked for.
                known = [k for k, m in lists.get("machines", {}).items() if m.get("kind") == kind]
                for other in processors[1:]:
                    wanted = defaultdict(list)
                    for program in sorted(programs[kind, other]):
                        if tried(lists, rules, program, kind, other): places = [None]
                        elif program not in sum(alone.values(), []) and not any(tried(lists, rules, program, kind, p) for p in processors):
                            places = [None]
                            alone.setdefault(other, []).append(program)
                        else:
                            places = [k for k in known if tried(lists, rules, program, kind, other, k)]
                            print(f"{key}: {program} is " + (f"asked for on the {other} of {', '.join(places)} only" if places else f"not asked for on the {other}") +
                                  f". No rule compares its releases on the {other} of {'the other phones' if places else 'a phone'}.", file=sys.stderr)
                        for place in places: wanted[place].append(program)
                    if wanted == {None: sorted(programs[kind, other])}: continue
                    processors.remove(other)
                    apart += [(other, place, dict(when, processor=other, bits=sorted(cpus[other]), runtime=some)) for place, some in wanted.items()]
                if len(processors) > 1: when["processor"] = processors
                when["bits"] = sorted({b for p in processors for b in cpus[p]})
            yield "nights", dict(id=key, machine="kind:" + kind, when=when, days=28)
            for other, place, some in apart:
                yield "nights", dict(id="-".join([key, other, *re.findall(r"[\w.]+", place or "")]), machine=place or "kind:" + kind, when=some, days=28)
            for p, some in alone.items():
                if some:
                    trial = dict(when, processor=p, bits=bits if p == cpu else sorted(cpus[p]), runtime=some)
                    yield "nights", dict(id=key + ("-trial" if p == cpu else f"-{p}-trial"), machine="kind:" + kind, when=trial, days=28, trial=True)

def tried(lists, rules, program, kind, cpu, machine=None):
    """Whether a rule for these machines already tries new releases of this program with a file that it can read. machine: one of them by its name."""
    import engines
    there = [dict(runtime=program, processor=cpu, model=f["model"], bits=f.get("facts", {}).get("bits"))
             for f in lists.files_for(program) if not read_lists.left_out(f, "", kind, cpu, program)]
    return any(r.get("trial") and {"kind:" + kind, machine} & {*engines.choices(r["machine"])} and any(engines.matches(r["when"], f) for f in there) for r in rules)

def main(a):
    folder = SHARED if getattr(a, "shared", False) else read_lists._mine()
    if "BENCH_MINE" in os.environ and folder != SHARED and not folder.is_dir() and (
            a.command in ("check", "list") or getattr(a, "example", False) or a.dry_run):
        stop(f"{folder} is missing. Check BENCH_MINE or create the folder.")
    mode = {"broken": "keep"} if a.command in ("list", "remove", "check") else {}
    lists = read_lists.read(SHARED, **mode) if folder == SHARED else read_lists.read(**mode)
    if a.command == "check":
        return check(lists)
    sys.stderr.writelines(fault + "\n" for fault in lists.faults)
    if a.command in ("list", "runtime"):
        for note in read_lists.mine_notes(lists):
            print(note, file=sys.stderr)
    if getattr(a, "example", False):
        return example()
    if a.command == "remove":
        return remove(a, folder, lists)
    if a.command == "list":
        print("Owner\tList\tID\tName or file and engines")
        for name in [a.name] if a.name else lists:
            if name not in lists:
                raise ValueError(f"Unknown list {name}.\n{ADD} list")
            for key, row in lists[name].items():
                local = own(folder, lists.where(name, key))
                if local or not a.mine:
                    label = row.get("label", "")
                    if name == "standards": label = json.dumps(row, ensure_ascii=False)
                    if name == "files":
                        engines = ", ".join(r["id"] for r in lists.runtimes_for(row))
                        label = row["from"] + "  " + (engines or "no engines")
                        for fact, rule in lists.get("facts", {}).items():
                            if rule["apart"] and "usual" not in rule and fact not in row.get("facts", {}):
                                label += f"  missing {fact}"
                    print("mine" if local else "shared", name, key, label, sep="\t")
        return
    entries, run = (discover(a, lists, folder), None) if a.command in ("model", "file") else changes(a, lists, folder)
    if entries is None:
        return
    if a.command == "nights" and not entries:
        return print("Already listed. Nothing added.")
    if a.command == "line" and a.name == "standards":
        import standard
        row = entries[0][1]
        at = standard.add(lists, row, dry=a.dry_run)
        if a.dry_run: print("Dry run. Nothing written.")
        return print(at, json.dumps(row, ensure_ascii=False, separators=(",", ":")))
    rows, known = [], {name: dict(lists.get(name, {})) for name, _ in entries}
    for name, row in entries:
        if a.command == "model" and "note" in row:
            row = {k: v for k, v in row.items() if k != "note"}
        if name == "files" and a.command != "line":
            mark = row.get("mark", "")
            if mark.startswith("sha256:") and not (a.command == "file" and a.id and folder != SHARED):
                wish = {k: row[k] for k in ("first_on", "beside_on", "made_for") if k in row}
                row = next((f for f in known["files"].values() if mark in (f.get("mark"), *f.get("also", []))
                            and all(f.get(k) == row.get(k) for k in ("model", "facts", "with"))), row)
                if any(row.get(k) != v for k, v in wish.items()):
                    raise in_the_shared_list(row, wish)
            if not lists.runtimes_for(row):
                print(f"{row['kind']}: no engine in the lists reads this kind yet. Add it to kinds.\n{ADD} runtime --example")
        key = read_lists.key_of(name, row)
        if name == "files" and (a.command == "model" or a.command == "file" and not a.id):
            # Another content under a generated id gets the name of its publisher, then a number.
            org, n = row["from"][3:].split("/")[0].lower() if row["from"].startswith("hf:") else "", 1
            while key in known[name] and any(known[name][key].get(k) != row.get(k) for k in ("from", "mark", "revision", "with")):
                key = "-".join(filter(None, (row["id"], org, str(n) if n > 1 or not org else "")))
                n += 1
            row = dict(row, id=key)
        if name == "files" and a.command != "line":
            run = ["--" + a.command, key if a.command == "file" else row["model"]]
        if name == "releases":      # 1.2.3 and v1.2.3 are one release
            key = next((k for k in known[name] if k[0] == key[0] and read_lists.release_text(k[1]) == read_lists.release_text(key[1])), key)
        existing = known[name].get(key)
        # A line of one's own may lie over a shared one where only its places differ: --first-on and --made-for propose such a line.
        apart = {k: 0 for k in ("first_on", "beside_on", "made_for") if k in row}
        if (name == "files" and a.command == "line" and existing and folder != SHARED and not own(folder, lists.where(name, key))
                and apart and row != existing and {**existing, **apart} == {**row, **apart}):
            existing = None
        personal = a.command == "model" and name == "models" and (a.thinks or a.say) or a.command == "machine" and a.also
        if personal and existing and folder != SHARED and not own(folder, lists.where(name, key)):
            existing = None
        if existing is None:
            rows.append((name, row))
            known[name][key] = row
        elif (name == "files" and a.command == "model" and
              all(existing.get(k) == row.get(k) for k in ("from", "mark", "revision"))):
            if row.get("facts", {}).get("bits") and not existing.get("facts", {}).get("bits"):
                raise ValueError(f"{row['from']} has no saved width. Refresh it with {ADD} file {join([row['from'], '--id', key])}{same_lists(a)}")
            continue
        elif existing != row:
            at = lists.where(name, key) if key in lists.get(name, {}) else "new files"
            raise ValueError(f"{at} id {key} already used. Pick another id")
    if a.command in ("model", "file"):
        rows += list(new_nights(lists, rows))
    if not rows or a.dry_run:
        print("Dry run. Nothing written." if a.dry_run else "Already listed. Nothing added.")
    locations = [name for name, _ in rows] if a.dry_run else read_lists.add_lines(folder, rows, getattr(a, "first", False))
    for at, (name, row) in zip(locations, rows):
        print(at, json.dumps(row, ensure_ascii=False, separators=(",", ":")))
        if name == "columns":
            print(*renamed(lists, row), sep="\n")
        if name == "models" and not a.dry_run:
            if a.command == "file" and folder == SHARED:
                print(f"Give it a name: change the label at {at}")
            elif a.command == "file":
                print(f"Give it a name: {ADD} model {join([row['id']])} --label \"Example 2B\"")
            elif not row.get("base"):
                print(f"{ADD} file PATH --model {join([row['id']])}{same_lists(a)}")
    if a.command in ("model", "file"):
        hint(a, lists, [row for name, row in rows if name == "files" and "made_for" not in row])
        if run and not a.dry_run:
            run = proposal(run, read_lists.read())
    if run and not a.dry_run:
        print("python3 next/run.py", join(run))

def proposal(args, lists):
    import io, run
    from contextlib import redirect_stderr
    # Ask the runner which questions it can measure without fetching or launching anything.
    here, tasks = run.Here(), lists.get("tasks", {})
    options = run.preview(wait=0, words=args, **{args[0][2:]: [args[1]]})
    try:
        with redirect_stderr(io.StringIO()):
            _, plan = run.make_plan(options, here.facts(), here.platform, lists)
    except (ValueError, OSError):
        return
    def priority(key):
        at = lists.where("tasks", key)
        if own(read_lists._mine(), at):
            return -int(at.rsplit(":", 1)[1])
        return tasks[key].get("prompt_tokens") or float("inf")
    questions = [r["asked"] for r in plan["rows"] if r["wants"]["answer"]]
    restricted = options.file and (file := lists["files"][args[1]]).get("made_for")
    if restricted:
        kind = plan["lines"]["machine"].get("kind") or run.KINDS[here.platform.split("-")[0]]
        questions = [q for q in questions if run.file_fits(file, plan["machine"], kind, q["processor"], q["runtime"])]
    if questions:
        chosen = min(questions, key=lambda q: priority(q["task"]))
        if restricted:
            args = [*args, "--runtime", chosen["runtime"], "--processor", chosen["processor"]]
        every = len({r["asked"]["task"] for r in plan["rows"]})     # not each task of the lists has a question for it
        print(f"Without --task it asks all {every} questions." if every > 1 else "Without --task it asks the same question.")
        return [*args, "--task", chosen["task"]]

def hint(a, lists, files):
    """Names that tell a processor. No program decides by a name: a person reads the page and says so."""
    known, told = "|".join(map(re.escape, lists.get("processors", {}))), {}
    for f in files if known else ():
        words = set(re.findall(f"(?<![a-z])(?:{known})", re.split(r"[/\\]", f["from"].rstrip("/\\"))[-1].lower()))
        if len(words) == 1:
            told.setdefault(words.pop(), []).append(f)
    for cpu, some in told.items():
        word, option = lists["processors"][cpu].get("label", cpu), join(["--made-for", f"*/{cpu}"])
        if a.command == "file":
            print(f"The name says {word}. If its page names it for the {word} alone, add {option}.")
        else:
            more = f", and {len(some) - 1} more" if len(some) > 1 else ""
            print(f"The name of {some[0]['id']} says {word}{more}. Where its page names it for the {word} alone:\n"
                  f"{ADD} file {join([some[0]['from']])}{same_lists(a)} {option}")

if __name__ == "__main__":
    args = arguments()
    try:
        main(args)
        if getattr(args, "unread", None):
            stop(args.unread, 3)
    except (KeyboardInterrupt, read_lists.BrokenList) as error:
        stop(str(error) or "Interrupted.", 2 if str(error) else 130)
    except Exception as error:
        source = getattr(args, "entry" if args.command == "runtime" else "source", None) or "next/add.py"
        message = str(error) or type(error).__name__
        if not re.match(r".+:\d+[: ]", message):
            message = f"{source}:{getattr(error, 'lineno', 1)} {message}"
        stop(message if ADD in message else f"{message}\n{ADD} {args.command} --help")
