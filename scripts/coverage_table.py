"""The table in results/summary/README.md: which runtime is measured on which device, made from the rows of device-runs.csv.

scripts/build_summary.py writes it below its list of files, so it holds what the stored runs hold. Stdlib only, no network.
"""
import collections
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "history_page"), HERE]
import names  # noqa: E402
from bench_common import TEXT_KINDS, in_cells  # noqa: E402
from records import PLATFORMS, SPEED_TASK  # noqa: E402
from render_leaderboard import on_lab_phone, place, why_not_counted  # noqa: E402

PROCESSORS = ("CPU", "GPU", "integrated GPU", "NPU")
# the tasks that have a page of their own: how a task id begins, what the task is, its page
OTHER_TASKS = (("endurance-chat-", "A long chat", "methodology/endurance.md"),
               ("asr-rtf-", "Speech recognition", "docs/asr-rtf-v1.md"),
               ("vl-", "A question about an image", "docs/vl-response-v1.md"),
               ("tts-rtf-", "Speech output", "docs/tts-rtf-v1.md"))

HEAD = """## Which runtime is measured on which device

The table is made from `device-runs.csv`. A cell says on which processors of the
device a runtime was measured and, for each of them, how many models have a stored run that counts
([which runs count](../../methodology/fairness-rules.md)): "GPU 24" = 24 models on the GPU. Several files of one model count once, and a
phone of a device lab is in the same line as our own phone of that name. On a lab phone a run on the CPU counts even where the phone held
the limit of its clock more than 15 % below the maximum; the rules say when such a run of our own phones counts. A build without a
release number, a nightly build for example, counts only where no release ran the same file in the same test. The runs are text tasks:
a short chat, long inputs and the engines' own speed tests. "–": no such run is stored, which does not mean that the runtime cannot run
there. A device without a line has no stored run that counts. "Newest run" is the day of the newest run that counts. The columns
`model_id` and `model_file` of `device-runs.csv` name the models and their files.
"""

OTHER_HEAD = """
### Other tasks

Runs of these tasks are stored too. The page of a task says how it is measured.
"""


def _in_order(name):
    """Sort key: Pixel 8a before Pixel 11 Pro."""
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", name)]


def _runtime(row):
    """The runtime's name. The speech output task runs its model on LiteRT itself, without LiteRT-LM."""
    return "LiteRT" if re.match(r"litert(-(?!lm)|$)", row["runtime"]) else names.runtime_of(row["platform"], row["runtime"])[0]


def _line(row):
    """What stands in one line of the week's page (standings.build_lines): one file of one runtime on one device, one task."""
    return (row["platform"], row["device"], row["runtime"], names.repo_of(row["model_id"]), names.file_name(row), row["task"],
            names.own_build(row["engine_version"]), row["task"] != "short-chat" and row.get("context_tokens"))


def _table(head, rows):
    return "\n" + "".join("| " + " | ".join(line) + " |\n" for line in (head, ["---"] * len(head), *rows))


def _by_device(devices):
    return sorted(devices, key=lambda device: (device[0], _in_order(device[1])))


def section(rows):
    """The section, from the rows of device-runs.csv. A lab phone and an own phone of the same name are one device. A run counts here
    where it counts on the week's page: a capped run of a lab phone does, a build without a release number does not where a release ran
    the same file in the same test. A build of one's own has a line of its own there, so it counts."""
    rows = [row for row in in_cells(rows) if row["task"] not in TEXT_KINDS]
    released = {_line(row) for row in rows if names.version_key(row["engine_version"])}
    models, newest, other = collections.defaultdict(set), {}, collections.defaultdict(lambda: collections.defaultdict(set))
    for row in rows:
        platform = PLATFORMS.index(row["platform"]) if row["platform"] in PLATFORMS else len(PLATFORMS)
        device = platform, names.device_name(row["device"], [])[0]
        runtime, where = _runtime(row), place(row["platform"], row["runtime"])
        if not SPEED_TASK.match(row["task"]):
            task = next((t for t in OTHER_TASKS if row["task"].startswith(t[0])), (row["task"], "", ""))
            other[task, runtime][device].add(where)
            continue
        cell, model, day = models[device, runtime, where], names.model_name(row["model_id"], row["model_file"]), row["timestamp"][:10]
        if model in cell and day <= newest[device] or not (row["decode_tps"] or row["prefill_tps"]):
            continue
        if not names.version_key(row["engine_version"]) and _line(row) in released or why_not_counted(row, on_lab_phone(row)):
            continue
        cell.add(model)
        newest[device] = max(newest.get(device, ""), day)

    known = [name for _, name in names.RUNTIMES]
    runtimes = sorted({runtime for (_, runtime, _), cell in models.items() if cell},
                      key=lambda name: (known.index(name) if name in known else len(known), name))
    lines = []
    for device in _by_device(newest):
        cells = [[f"{where} {len(models[device, runtime, where])}" for where in PROCESSORS if models.get((device, runtime, where))]
                 for runtime in runtimes]
        lines.append([device[1], *(", ".join(cell) or "–" for cell in cells), newest[device]])
    text = HEAD + _table(["Device", *runtimes, "Newest run"], lines)
    if other:
        order, lines = [*OTHER_TASKS, *sorted({task for task, _ in other} - set(OTHER_TASKS))], []
        for (task, runtime), on in sorted(other.items(), key=lambda item: (order.index(item[0][0]), item[0][1])):
            begins, name, about = task
            lines.append([f"[{name}](../../{about}), `{begins}*`" if name else f"`{begins}`", runtime, "; ".join(
                f"{device[1]}: " + ", ".join(where for where in PROCESSORS if where in on[device]) for device in _by_device(on))])
        text += OTHER_HEAD + _table(["Task", "Runtime", "Devices"], lines)
    return text
