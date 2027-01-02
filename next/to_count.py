"""List the files whose missing checks hold back a new file's turn on the public page, then those that hold back green."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
from next import choose, make, read, read_lists
from next.page import contract
import answers
import render_leaderboard as board

MLX = "mlx-swift"
SPEED = "decode_tps"


def held(view):
    """Use the displayed speeds before rounding, as coloured() in page.js does."""
    for row in view["rows"]:
        for mode in view["views"]:
            numbers = [view["numbers"][str(i)] for cell in row["cells"].values()
                       if (i := cell.get("show", {}).get(mode["id"], {}).get(SPEED)) is not None]
            if len(numbers) < 2:
                continue
            speeds = [(n["values"][SPEED]["v"], n) for n in numbers]
            best = max(v for v, _ in speeds)
            if any(set(n.get("uncoloured", ())) - {"unchecked"} for v, n in speeds if v == best):
                continue
            for v, n in speeds:
                if "unchecked" in n.get("uncoloured", ()) and 100 * (best - v) <= 5 * best * (1 + 1e-12):
                    yield row, n


def beside(lists):
    """The files that a list has measured in turns with the one that goes first. None of them takes its place before its answers are checked."""
    for line in lists.get("files", {}).values():
        if line.get("beside_on"):
            for runtime in lists.runtimes_for(line)[:1]:
                yield dict(id=None, model=line["model"]), dict(file=line, runtime=runtime["id"])


def pinned(f):
    return (re.fullmatch("[a-f0-9]{64}", f["sha256"]) and re.fullmatch("[a-f0-9]{40}", f["revision"])
            and f["bytes"] > 0 and f["repo"] and (f["file"] or f["runtime"] == MLX))


def systems(f, devices, known, public):
    """Give Linux first call on the sizes it already takes. WSL is Linux on the PC."""
    why = answers.nowhere(f)
    if why:
        return [], "waiting for a tool: " + why
    if not pinned(f):
        return [], "missing public file, size or revision"
    if f["sha256"] not in known or f["ref"] not in public:
        return [], "missing public pin"
    choices = []
    for system, key in (("linux-cpu", "linux-cpu"), ("windows", "winpc"), ("wsl", "winpc")):
        if system == "wsl" and f["runtime"] != MLX:
            continue
        settings = devices.get(key, {}).get("answers")
        if settings is None or settings is False:
            continue
        limit = settings.get("max_gb") if isinstance(settings, dict) else None
        if not contract._finite(limit) or not limit:
            raise ValueError(f"Invalid {key}.answers.max_gb")
        args = SimpleNamespace(device="linux-cpu" if system == "wsl" else system,
                               max_gb=limit, missing=True, backend=None)
        if system == "wsl" and answers.program_for(f) != MLX:       # mlx-vlm is not there
            continue
        if not answers.unavailable(f, args, probe=False):
            choices.append(system)
    return choices, "" if choices else "above the size limits"


def plans(view, lists, models, bits, counts, devices):
    """Match by content, including aliases for the weights of an MLX folder."""
    known, public = answers.maths.known_files(ROOT), answers.maths.known_names(ROOT)
    tracked, mlx, names = {}, defaultdict(list), {}
    for model in models:
        key = lists.model_of(model["base"]) or model["id"]
        names[key] = model["name"]
        for f in model["files"]:
            mark = "sha256:" + f["sha256"]
            tracked[mark] = f

    def plan(line, runtime):
        mark = line["mark"]
        if line.get("kind") == "mlx":
            runtime = MLX
        f = tracked.get(mark)
        if not f:
            source = line.get("from", "")
            parts = source[3:].split("/", 2) if source.startswith("hf:") else []
            name = parts[2] if len(parts) == 3 else ("" if parts else source)
            shards = re.search(r"-00001-of-(\d{5})", name)
            f = dict(repo="/".join(parts[:2]), file=name, revision=line.get("revision") or "",
                     bytes=line.get("bytes") or 0, sha256=mark[7:] if mark.startswith("sha256:") else "",
                     shards=int(shards[1]) if shards else 1)
        # Copy only the fields needed by --file-plan. The worker supplies source_directory.
        entry = {k: f[k] for k in ("repo", "file", "revision", "bytes", "sha256", "shards")}
        model = line["model"]
        ref = answers.model_list.ref_of(f) if f["repo"] else f["file"] or model + "/" + runtime
        if f.get("model_type"):
            entry["model_type"] = f["model_type"]
        entry.update(runtime=runtime, mark=mark, model=names.get(model, model), ref=ref, model_id=f["repo"])
        entry["systems"], entry["waiting"] = systems(entry, devices, known, public)
        entry["owner"] = next(iter(entry["systems"]), None)
        return entry

    def size(line):
        # answers_list needs a measured width and a usable number of bits per step.
        data = bits.get(line["mark"][7:])
        if data and board._step_bits(data, listed=False):
            return answers.model_bits.size_class(data)

    def counted(line):
        return line["mark"] in counts or any(
            mark in counts for mark in line.get("also", ()) if mark.startswith("sha256:"))

    # Only the file list supplies the model link used by the page's verdict.
    for line in lists.files_for(MLX):
        if width := size(line):
            mlx[line["model"], width].append(line)

    def lightest(other):
        return board._step_bits(bits[other["mark"][7:]], listed=False), other["mark"]

    files, rows, pairs, first = {}, defaultdict(set), {}, set()
    for row, n in [*beside(lists), *held(view)]:
        mark = n.get("file", {}).get("mark")
        if not mark:
            continue
        # Only the list's explicit aliases identify the same content across revisions.
        line = lists.file_of(mark) or dict(mark=mark, model=row["model"])
        key, model = line["mark"], line["model"]
        if answers.asked.not_asked(model) or n.get("checked") is False:
            continue
        if key in counts and not counts[key].get("uncompared"):
            continue
        missing = not n.get("checked") and not counted(line)
        reference = line.get("kind") == "mlx" or n["runtime"] == MLX
        others = mlx[model, size(line)] if not reference and lists.file_of(key) else []
        compared = reference or any(map(counted, others))
        mate, alternatives = None, {}
        if not compared:
            for other in sorted(others, key=lightest):
                candidate = plan(other, MLX)
                if not candidate["owner"]:
                    continue
                if mate:
                    alternatives[candidate["mark"]] = candidate["owner"]
                else:
                    mate = candidate["mark"]
                    files[mate] = candidate
                    rows[mate] |= {row["id"]} - {None}
        if missing or not (compared or mate):
            if key not in files:
                files[key] = plan(line, n["runtime"])
            rows[key] |= {row["id"]} - {None}
            if row["id"] is None:
                first.add(key)
            if mate:
                pairs[key] = mate
                # The PC can lose WSL at the program check. Send choices without queuing extra counts.
                if alternatives:
                    files[key]["alternatives"] = alternatives
            elif not compared and not files[key]["waiting"]:
                files[key].update(systems=[], owner=None, waiting="no comparable MLX file of this model and size")

    def order(k):
        return k not in first, -len(rows[k]), files[k]["bytes"] or float("inf"), k

    # A shared reference can hold back more rows than any of its partners.
    seen, partner = set(), {}
    ordered = sorted(files, key=order)
    for key in ordered:
        if key in pairs:
            partner.setdefault(pairs[key], key)
    for key in ordered:
        if key in seen:
            continue
        for k in (key, pairs.get(key) or partner.get(key)):
            if k and k not in seen:
                seen.add(k)
                yield dict(files[k], rows=len(rows[k]), pair=pairs.get(k))


def check_view(view):
    """Check the fields used for colour even where only one speed is shown."""
    def require(ok, field):
        if not ok:
            raise ValueError(f"Missing or invalid {field} in view.json. Make the page again.")

    for name, kind in (("rows", list), ("views", list), ("numbers", dict)):
        require(isinstance(contract._at(view, name), kind), name)
    modes = [contract._at(v, "id") for v in view["views"]]
    require(modes and all(map(contract._text, modes)), "views.id")
    if "measures" in view:
        require(isinstance(view["measures"], list) and any(contract._at(m, "id") == SPEED for m in view["measures"]),
                "measures.decode_tps")
    withheld = {(x["row"], x["view"]) for x in view.get("withheld", ())}
    for row in view["rows"]:
        for field in ("id", "model"):
            require(contract._text(contract._at(row, field)), "rows." + field)
        require(isinstance(row.get("cells"), dict), "rows.cells")
        for runtime, cell in row["cells"].items():
            require(isinstance(cell, dict) and isinstance(cell.get("show", {}), dict), "cells.show")
            require(isinstance(cell.get("all", []), list), "cells.all")
            for mode in modes:
                shown = cell.get("show", {}).get(mode, {})
                require(isinstance(shown, dict), "show")
                if SPEED not in shown:
                    why = contract._at(cell, "why", mode) or contract._at(cell, "why", "*")
                    # "Not part" explains gaps beside a selected measure, never a missing selection.
                    if why == choose.F.NOT_PART and not shown:
                        why = None
                    require(cell.get("all") == [] or (row["id"], mode) in withheld
                            or contract._text(why) or contract._text(contract._at(why, SPEED)), "show." + mode + "." + SPEED)
                    continue
                i = shown[SPEED]
                n = view["numbers"].get(contract._number_id(i))
                require(isinstance(n, dict) and i in cell.get("all", [i]), "show.decode_tps number id")
                require(n.get("runtime") == runtime and contract._text(runtime), "numbers.runtime")
                require(contract._text(contract._at(n, "file", "mark")), "numbers.file.mark")
                require(contract._finite(contract._at(n, "values", SPEED, "v")), "values.decode_tps.v")
                checked, reasons = n.get("checked"), n.get("uncoloured", [])
                require(checked is None or type(checked) is bool, "numbers.checked")
                require(isinstance(reasons, list) and all(r in ("answers", "unchecked", "passes", "estimate") for r in reasons)
                        and len(set(reasons)) == len(reasons)
                        and (checked is not None or "unchecked" in reasons)
                        and (checked is not False or "answers" in reasons), "numbers.uncoloured")


def inventory(devices, view=None):
    if view is None and not make.RAW.is_dir():
        raise ValueError("results/raw is missing. The page needs the speed records to choose its rows.")
    lists = read_lists.read(make.HERE / "lists")
    if view is None:
        launches, _ = read.read(make.RAW, lists, tree="")
        view, _, _ = choose.choose(launches, lists, make.options(lists))
    else:
        with Path(view).open(encoding="utf-8") as stream:
            view = json.load(stream, object_pairs_hook=make.unique_object)
        check_view(view)
    return list(plans(view, lists, board._tracked_models(), board._known_bits()[0],
                      read_lists.answers(lists), devices))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jsonl", action="store_true", help="one plan per line")
    parser.add_argument("--view", type=Path, help="read the page's view.json instead of the speed records")
    args = parser.parse_args()
    devices = json.loads((ROOT / "ops/dashboard-v1/schedule.json").read_bytes())["devices"]
    try:
        files = inventory(devices, args.view)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        parser.exit(2, f"{exc}\n")
    if not args.jsonl:
        print("Rows     GB  Program     Systems (first takes it)  File")
    for f in files:
        if args.jsonl:
            print(json.dumps(f))
        else:
            print(f"{f['rows']:4} {f['bytes']/1e9:6.2f}  {f['runtime']:11} {', '.join(f['systems']) or '-':25} {f['ref']} {f['waiting']}".rstrip())


if __name__ == "__main__":
    main()
