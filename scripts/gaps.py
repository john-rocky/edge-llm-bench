"""Why a table of this repository has no number at a place, and which lists its tables are made of.

The reasons stand in files of this checkout: ops/dashboard-v1/schedule.json says when a list runs on a device, the lists
(matrices/*.cells) say which rows a device leaves out and why, the comment lines that scripts/model_list.py writes into them say
why a followed model has no row, and models/tracked-models.json says for which runtime a model has no public file.
`./bench dashboard` and `./bench page` read them here. No network.
"""
import collections
import datetime
import glob
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
for folder in ("why_slow", "history_page", ""):
    sys.path.insert(0, os.path.join(HERE, folder))
import names  # noqa: E402
import not_run  # noqa: E402
import where_row as where  # noqa: E402
from reasons import reason_text  # noqa: E402
from bench_common import prompt_key
from render_dashboard import arm_of, ctx_key, exclusion, exclusion_device_keys, load_cells  # noqa: E402
from validate_cells import canonical_cell_line, parse_line  # noqa: E402

ONCHANGE = "matrices/dashboard-tracked-onchange-v1-{}.cells"
ON_CHANGE = "no schedule runs it. A person starts it when its model enters the list and when a runtime's version changes"
IN_NO_LIST = "no list of this repository asks for it on this device"
SET_WORDS = {"w4": "4-bit", "w8": "8-bit", "w4e8": "4-bit, embedding 8-bit", "w4h8": "4-bit, embedding and head 8-bit"}
HEADING = re.compile(r"# --- (.+?)(?: (w[48](?:[eh]8)?))?(?: ---|: (.+))$")
PLATFORM = {"iphone": "ios", "ddp": "android"}      # the schedule's word -> the lists'


def key_of(cell):
    """What makes two lines of two lists the same row."""
    opts = cell["opts"]
    return (cell["platform"], cell["arm"], cell["model_id"], cell["task"], cell["context_tokens"], os.path.basename(opts.get("file") or ""), opts.get("beside")) + prompt_key(opts)


def headings(path):
    """The comment lines of a generated list -> ({line number: the name of its row}, [(name, why it has no row)])"""
    named, without, name = {}, [], None
    with open(path, encoding="utf-8") as fh:
        for number, line in enumerate(fh, 1):
            found = HEADING.match(line.strip())
            if found:
                name = f"{found.group(1)}, {SET_WORDS[found.group(2)]}" if found.group(2) else None
                if found.group(3):
                    without.append((name or found.group(1), found.group(3)))
            elif name and line.strip() and not line.startswith("#"):
                named[number] = name
    return named, without


def bare(file):
    return re.sub(r"\.(litertlm|gguf|pte|onnx)$", "", os.path.basename(file or "").lower())


class Gaps:
    words = staticmethod(reason_text)

    def __init__(self, root, today):
        self.root, self.today, self.lists = root, today, where.Lists(root)
        self.exclusion_keys = exclusion_device_keys(self.lists.schedule, root)
        self.of_arm, self.of_column = collections.defaultdict(list), collections.defaultdict(list)
        for row in where.load(root, self.lists):
            self.of_arm[row.device, row.arm, row.model_id, row.task].append(row)
            column = f"{row.runtime} ({row.variant})" if row.variant else row.runtime
            for model in {row.model, names.model_name(row.model_id, row.file)}:
                self.of_column[row.device, row.processor, model, row.task, column].append(row)
        self.changes = {(c["platform"], c["arm"], c["model_id"], c["task"]) for path in self.on_change() for c in load_cells(path)}
        self.files = collections.defaultdict(list)      # a repository -> its files in the list of followed models
        try:
            with open(os.path.join(root, "models", "tracked-models.json"), encoding="utf-8") as fh:
                for model in json.load(fh)["models"]:
                    for file in model["files"]:
                        self.files[file["repo"].lower()].append((model, bare(file.get("file")), file.get("set")))
        except (OSError, ValueError, KeyError):
            pass

    def on_change(self):
        return [path for platform in ("mac", "ios", "android") if os.path.isfile(path := os.path.join(self.root, ONCHANGE.format(platform)))]

    # ---------------------------------------------------------------- the lists of the table

    def cells(self, standing, rows=None):
        """Every row of the table: the standing list, then what the other lists of the schedule add, then the lists for a new model or
        version. rows: the summary's (render_dashboard.context_of). asked: the devices a list runs the row on; runs: those where a list runs it although another leaves it out."""
        devices, found = self.lists.devices, {}

        def add(path, keys, more):
            named, _ = headings(path)
            for cell in load_cells(path, rows):
                known = found.setdefault(key_of(cell), {**cell, "asked": set(), "runs": set(), "skips": {}, "more": more,
                                                        "model": named.get(cell["line"]) or self.label(cell)})
                known["asked"] |= {devices[key]["identifier"] for key in keys}
                for key in keys:
                    ident = devices[key]["identifier"]
                    if why := exclusion(cell, (self.exclusion_keys[key],)):
                        known["skips"][ident] = why
                    else:
                        known["runs"].add(ident)

        add(standing, [], False)        # first, in its own order; the devices that run it follow with their lists
        for key in devices:
            for entry in self.lists.entries(key):
                add(os.path.join(self.root, entry["cells"]), [key], True)
        for path in self.on_change():
            platforms = {c["platform"] for c in load_cells(path)}
            add(path, [key for key, dev in devices.items() if dev.get("auto") is not False and dev["platform"] != "ddp"
                       and PLATFORM.get(dev["platform"], dev["platform"]) in platforms], True)
        return list(found.values())

    def label(self, cell):
        """The name of a row that its list gives none: the model's own instead of its file's, where that is known."""
        if "/" not in cell["model"]:
            return cell["model"]
        file = cell["opts"].get("file") or ""
        bits = SET_WORDS.get(self.known(cell["model_id"], file)[1])
        return names.model_name(cell["model_id"], file) + (f", {bits}" if bits else "")

    def known(self, model_id, file):
        """(the followed model that a file belongs to, the bits of the file), None for what the list does not say."""
        repo = names.repo_of(model_id)
        name, found = bare(file or model_id[len(repo) + 1:]), self.files.get(repo.lower(), [])
        exact = [x for x in found if name and x[1] == name] or found
        models, sets = {x[0]["id"]: x[0] for x in exact}, {x[2] for x in exact}
        return (next(iter(models.values())), sets.pop() if len(sets) == 1 else None) if len(models) == 1 else (None, None)

    def no_file(self, runtime, neighbours):
        """That a runtime has no public file of the model, where the list of followed models says so. neighbours: (model id, file) of the
        other runtimes in the row."""
        runtime = re.sub(r"-(gpu|cpu)$", "", runtime)
        for model_id, file in neighbours:
            model, bits = self.known(model_id, file)
            said = [per[runtime] for name, per in (model["sets"].items() if model else ()) if runtime in per and bits in (None, name)]
            if said and all(isinstance(x, dict) and x.get("missing") for x in said):
                same = "" if all(x["missing"] == "no public file" for x in said) else " with the same bits as the others in this row"
                return f"there is no public file of this model for {runtime}{same}"
        return None

    def without_rows(self, ident, shown=()):
        """{why: the followed models that no list runs on this device}. shown: the models with a row in the table: one without a
        set for every runtime can still have rows of its own in a weekly list."""
        found = collections.defaultdict(list)
        for key in self.lists.keys.get(ident, ()):
            dev = self.lists.devices[key]
            path = os.path.join(self.root, ONCHANGE.format(PLATFORM.get(dev["platform"], dev["platform"])))
            if dev["platform"] == "ddp" or dev.get("auto") is False or not os.path.isfile(path):
                continue
            for name, why in headings(path)[1]:
                why = re.sub(r"^no rows, ", "", why)
                if why.startswith("its rows are in ") or why.startswith("no complete set") and name in shown:
                    continue        # and those lists are part of the table
                if why.startswith("no complete set"):
                    why = "no public files with the same bits for every runtime"
                elif why.split(":")[0] in self.lists.devices:
                    why = next((part.split(": ", 1)[1] for part in why.split("; ") if part.startswith(f"{key}: ")), "")
                if limit := re.fullmatch(r"the largest file is [\d.]+ GB, over this device's ([\d.]+) GB", why):
                    why = f"a file is larger than the {limit.group(1)} GB that this device can run"
                if why and name not in found[why]:
                    found[why].append(name)
        return {why: there for why, there in found.items() if there}

    # ---------------------------------------------------------------- why there is no number

    def program_too_old(self, key, row, opts):
        """The last of the past seven days on which a run on a device left the row out for its old program (scripts/not_run.py), or None."""
        def is_line(platform, runtime, model_id, task, other):      # a list writes litert-lm, the page LiteRT-LM: both have the arm
            return ((platform, arm_of(platform, runtime, other)) == (row.platform, row.arm)
                    and canonical_cell_line("", "", model_id, task, other) == canonical_cell_line("", "", row.model_id, row.task, opts))
        for back in range(8) if opts.get("native-prompt") else ():
            day = self.today - datetime.timedelta(days=back)
            for path in glob.glob(os.path.join(self.root, "results", "raw", f"{day}-dashboard-v1-{key}-*", "SESSION.json")):
                session = where.session_of(os.path.relpath(os.path.dirname(path), self.root), self.root)
                if any(is_line(*parse_line(d["row"])) for d in not_run.of(session, not_run.TOO_OLD)):
                    return day
        return None

    def next_turn(self, row):
        """When a row has its next turn, or why it never has one."""
        keys = self.exclusion_keys if self.lists else {}
        run = [x for x in row.lists if not where.left_out(keys.get(x[0], x[0]), x[3])]
        if days := [day for key, _, _, opts in run if (day := self.program_too_old(key, row, opts))]:
            return (f"not measured yet: on {max(days):%-d %B} the program on this device did not know an option of the row "
                    "(native-prompt=text). A newer program measures it")
        for key, entry, _, opts in run or row.lists:
            if why := where.left_out(keys.get(key, key), opts):
                return f"the list leaves it out on this device: {reason_text(why)}"
            return f"not measured yet. Next: {where.turn(row, key, entry, self.today, self.lists)}"
        if (row.platform, row.arm, row.model_id, row.task) in self.changes:
            return f"not measured yet: {ON_CHANGE}"
        return f"not measured yet: {IN_NO_LIST}"

    def cell(self, cell):
        """Why a row of the table (render_dashboard.build) has no number."""
        arm, _, beside = cell["arm"].partition(" ")
        file, context = os.path.basename(cell["file"] or ""), cell["context_tokens"]

        def is_row(r):      # by its records or by its lines: a record can name a file inside the folder that the list names
            lines = [opts for _, _, _, opts in r.lists]
            return (r.text == (cell.get("native_prompt") == "text")
                    and context in ("", r.context, *(ctx_key(opts.get("context-was")) for opts in lines))
                    and (not file or not r.file or file in (r.file, *(os.path.basename(opts.get("file") or "") for opts in lines))))

        fits = [r for r in self.of_arm.get((cell["device"], arm, cell["model_id"], cell["task"]), ()) if is_row(r)]
        row = max(fits, key=lambda r: bool(r.lists), default=None)
        if not row:
            row = where.Row(cell["platform"], cell["device"], arm, cell["model_id"], os.path.basename(cell["file"]), cell["task"],
                            ctx_key(cell["context_tokens"]), cell["device_display"], text=cell.get("native_prompt") == "text")
        if beside and row.lists:    # the row's own lines come first; this is the one of the other version
            row = where.Row(row.platform, row.device, row.arm, row.model_id, row.file, row.task, row.context, row.shown_device, row.top1, row.text)
            row.lists = [x for r in fits for x in r.lists if x[3].get("beside") == beside]
        return self.next_turn(row)

    def no_line(self, arm, elsewhere, neighbours):
        """Why a place of the table has no line in any list. elsewhere: has this runtime another row of the same model in the table?
        neighbours: (model id, file) of the runtimes that have a line there."""
        if elsewhere:
            return "this runtime runs another file or context size of the model: it has a row of its own"
        if " " in arm:
            return "this version runs beside the pinned one for some models only"
        return self.no_file(arm, neighbours) or IN_NO_LIST

    def place(self, device, processor, model, task, column, neighbours):
        """Why the page has no number of a runtime in a row; None where it was measured: then the page itself knows more."""
        models = dict.fromkeys([model, *(names.model_name(mid, file) for mid, file in neighbours)])
        rows = list(dict.fromkeys(row for name in models for row in self.of_column.get((device, processor, name, task, column), ())))
        if any(row.runs for row in rows):
            return None
        if rows:
            return self.next_turn(max(rows, key=lambda r: bool(r.lists)))
        return self.no_file(column, neighbours) or IN_NO_LIST
