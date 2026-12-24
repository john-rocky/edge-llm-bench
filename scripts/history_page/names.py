"""The names on the page: runtimes, processors, versions, devices, models, and the number of bits a model file stores.

They come from the record and from the lists of this repository (environment.lock.json, android/ddp/devices.json,
models/tracked-models.json, models/file-bits.json); a name no list knows is shown as the record has it.
"""
import functools
import json
import os
import re

from records import ROOT
import render_leaderboard as judge
from bench_common import METAL_ARM, DEVICE_DISPLAY, LOGICAL_MODELS, drafter_of
from render_dashboard import model_row

PIVOT = "LiteRT-LM"   # where a runtime ran several files of a model, the rows are laid out around this one's

# arm id of the records -> the runtime's name. MLX has two packages, and both are never called by one name.
RUNTIMES = (("litert-lm", PIVOT), ("llama.cpp", "llama.cpp"), ("mlx-swift", "MLX (Swift package)"),
            ("mlx-lm", "MLX (Python package)"), ("executorch", "ExecuTorch"), ("onnxruntime-genai", "ONNX Runtime"),
            ("core-ai", "Core AI"), ("uzu", "uzu"))
PROCESSORS = {"cpu": "CPU", "xnnpack": "CPU", "ynnpack": "CPU", "gpu": "GPU", "igpu": "GPU", "vulkan": "GPU",
              "webgpu": "GPU", "cuda": "GPU", "mlx": "GPU", "npu": "NPU", "ane": "NPU", "qnn": "NPU", "coreml": "Core ML"}
EXTRA_WORDS = {"ynnpack": "YNNPACK", "xnnpack": "XNNPACK", "igpu": "integrated GPU", "cuda": "CUDA", "metal": "Metal build"}


# One colour for each runtime (style.css), whichever runtime the page is about.
COLOURS = {PIVOT: "s1", "llama.cpp": "s2", "MLX (Swift package)": "s3", "MLX (Python package)": "s3", "ExecuTorch": "s5",
           "ONNX Runtime": "s7"}
OTHER_COLOUR = "s4"


def runtime_of(platform, arm):
    """An arm id -> (name, processor, variant): 'litert-lm-gpu' -> ('LiteRT-LM', 'GPU', ''), 'litert-lm-cpu-xnnpack' ->
    ('LiteRT-LM', 'CPU', 'XNNPACK'). A bare arm runs on the CPU on Android, Windows and Linux and on the GPU on a Mac or
    an iPhone (render_dashboard.arm_of)."""
    base, name = next(((b, n) for b, n in RUNTIMES if arm == b or arm.startswith(b + "-")), (arm, arm))
    words = arm[len(base) + 1:].split("-") if arm != base else []
    processor = next((PROCESSORS[w] for w in words if w in PROCESSORS), None)
    if processor is None:
        processor = "GPU" if platform in ("mac", "ios") else "CPU"
    # the first word is the processor itself, but for llama.cpp-cuda, which stands beside llama.cpp-gpu
    extra = [EXTRA_WORDS[w] for i, w in enumerate(words) if w in EXTRA_WORDS and (i or base == "llama.cpp" or arm == METAL_ARM)]
    extra += [{"on": "with a helper model that guesses ahead", "off": "without a helper model, the likeliest word each time"}[half]
              for half in [drafter_of(arm)] if half]
    return name, processor, ", ".join(extra)


def _registry(path):
    try:
        with open(os.path.join(ROOT, path), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _tags(node, out):
    """revision -> release tag, wherever environment.lock.json names both."""
    if isinstance(node, dict):
        if isinstance(node.get("tag"), str) and isinstance(node.get("revision"), str):
            out[node["revision"]] = node["tag"]
        for child in node.values():
            _tags(child, out)
    return out


_TAGS = _tags(_registry("environment.lock.json"), {})


OWN_BUILD = re.compile(r"own-(.+)-([0-9a-f]{8})")   # an engine build of the person who measures, beside the release


def own_build(engine):
    """The label of a build of one's own ("own-<label>-<8 digits of the archive's sha256>"), else ''."""
    match = OWN_BUILD.fullmatch(engine or "")
    return match.group(1) if match else ""


def runtime_named(text):
    """'litert-lm' or 'LiteRT-LM' -> 'LiteRT-LM'; None for a runtime this bench does not know."""
    return next((name for arm, name in RUNTIMES if text.lower() in (arm, name.lower())), None)


def version_name(engine):
    """The one name a version has on the page: the tag as recorded, the release of a recorded commit, else its
    first 8 digits; of ONNX Runtime its own version and GenAI's; of any other text with several programs in it, the
    first version."""
    if own_build(engine):
        return OWN_BUILD.fullmatch(engine).group(2)
    if re.fullmatch(r"[0-9a-f]{40}", engine or ""):
        return _TAGS.get(engine, engine[:8])
    if (engine or "").startswith("file "):       # a model file in the place of a version (news._files)
        return engine
    onnx = re.match(r"onnxruntime-genai (\d+(?:\.\d+)+)(?:.*? \+ onnxruntime(?:-android)? (\d+(?:\.\d+)+))?", engine or "")
    if onnx:                                     # two programs, each with releases of its own: either one can be the new one
        return f"{onnx[2]} with GenAI {onnx[1]}" if onnx[2] else f"GenAI {onnx[1]}"
    first = re.search(r"\d+(?:\.\d+)+", engine or "") if " " in (engine or "") else None
    return first.group() if first else engine or "version not recorded"


@functools.lru_cache(maxsize=None)
def version_key(engine):
    """Sortable form of a release name (v0.21.0, 0.33.0, b13368, b11469-snapdragon); None for any other build."""
    engine = _TAGS.get(engine, engine or "")
    match = re.fullmatch(r"v?(\d+(?:\.\d+)+)", engine) or re.fullmatch(r"b(\d+)(?:-[a-z]+)?", engine)
    return tuple(int(x) for x in match.group(1).split(".")) if match else None


BETWEEN = re.compile(r"\b(?:main|head|patch)\b|-\d+-g[0-9a-f]{7,}|\b[0-9a-f]{40}\b")


def by_number(engine):
    """Can anybody fetch this version by its number? Not a build of one's own, and not one from the source between two versions: its name is a commit
    (main-5dcf06020, 1.0.0-10-gbd3c539, 40 digits that no release has) or says that it was patched. A daily package has a number."""
    return not own_build(engine) and (version_key(engine) is not None or not BETWEEN.search(engine or ""))


def same_version(one, other):
    """Do two names stand for one version? A release tag, a build's label, what a record says."""
    return one == other or version_key(one) is not None and version_key(one) == version_key(other)


def device_name(ident, sessions):
    """-> (name, note). A cloud phone says so: another unit of the same phone may stand elsewhere on the page."""
    match = re.fullmatch(r"(.+) \(DDP (.+)\)", ident)
    bare, catalog = match.groups() if match else (ident, None)
    name = None
    for s in sessions:
        if s.get("device_identifier") == ident or (catalog and s.get("device") == catalog):
            name = s.get("device_name") or s.get("device_display") or name
    if name is None and catalog:
        name = (_registry("android/ddp/devices.json").get(catalog) or {}).get("display")
    name = re.sub(r" \(DDP .+\)$", "", name or DEVICE_DISPLAY.get(ident) or DEVICE_DISPLAY.get(bare, bare))
    if catalog:
        return name, f"cloud phone {catalog}"
    return name, "" if name == ident else ident


# ---------------------------------------------------------------- models

_FORMAT_WORDS = re.compile(r"[-_](gguf|mlx|litert|litert-lm|onnx|pure|int[248]|w[48]|[2-8]bit|q[2-8](_\w+)*|qat|optiq|\d+-?bit)$", re.I)


def _without_format(name):
    while _FORMAT_WORDS.search(name):
        name = _FORMAT_WORDS.sub("", name)
    return name


def _model_lists():
    """What models/ knows about files: repo, (repo, file) and the words of a repo's name -> model name, None where several models fit;
    model name -> size; (repo, file) and sha256 -> bits. The list calls some models "Tiny 1B (Q4_K_M)" and has files with other bits for
    them: the name stands without the bits."""
    names, sizes, bits = {}, {}, {}
    by_sha = _registry("models/file-bits.json")
    for model in _registry("models/tracked-models.json").get("models", []):
        name = re.sub(r" \([QF]\d\w*\)$", "", model["name"])
        for f in model.get("files", []):
            repo = f["repo"].lower()
            for key in (repo, (repo, os.path.basename(f["file"]).lower()), _without_format(repo.split("/")[-1])):
                names[key] = name if names.get(key, name) == name else None
            found = by_sha.get(f.get("sha256"))
            if found:
                bits[(f["repo"].lower(), os.path.basename(f["file"]))] = found
        sizes[name] = model.get("params_b")
    return names, sizes, by_sha, bits


MODEL_NAMES, MODEL_SIZES, BITS_BY_SHA, BITS_BY_FILE = _model_lists()


SHOWN = {m["name"]: m["shown"] for m in _registry("models/tracked-models.json").get("models", []) if m.get("shown")}


def shown_model(name):
    """A model's name for a reader: "LFM3-VL-2B (text only)". The rows and changes.json keep the short one, their key."""
    return SHOWN.get(name, name)


def repo_of(model_id):
    return "/".join(model_id.split("/")[:2])


def bits_label(cls):
    """The class of bits_of as it stands behind a model's name where the page has more than one file of the model."""
    return f"{cls}-bit" if isinstance(cls, int) else str(cls or "bits not known")


def listed_file(model_id, file):
    """-> (name, class of its bits) of a file that a list names and no record."""
    row = {"model_id": model_id, "model_file": file, "quantization": "", "_sha256": ""}
    return file_name(row), bits_of(row)["class"]


def file_label(model_id, file, files):
    """What stands behind the model of a row without a number where the run had another file of that model: its bits, or the file's name
    where those are not known or the same, else ''. files: {name of a file: the class of its bits} of the model's files in the run."""
    def stem(name):
        return re.sub(r"\.(gguf|litertlm|pte|onnx)$", "", os.path.basename(name))
    name, bits = listed_file(model_id, file)
    others = {cls for other, cls in files.items() if stem(other) != stem(name)}
    return "" if not name or not others else f"({os.path.basename(name)})" if bits is None or bits in others else bits_label(bits)


def model_name(model_id, file=""):
    """One name for one model, whichever publisher's file a runtime runs. A repository with several models says nothing about the
    model: there the folder and the file do. Where no name fits, or more than one, the file's own name stands: no guess."""
    repo = repo_of(model_id)
    several, path = MODEL_NAMES.get(repo.lower(), "") is None, "/".join(filter(None, (model_id[len(repo) + 1:], file)))
    said, base = (path if several else model_id).lower(), os.path.basename(path)
    fits = {model_row(pattern) for pattern, _ in LOGICAL_MODELS if pattern in said}
    if len(fits) == 1:
        return fits.pop()
    listed = MODEL_NAMES.get((repo.lower(), base.lower())) or MODEL_NAMES.get(repo.lower())
    if listed and not fits:
        return listed
    name = _without_format(re.sub(r"\.(gguf|litertlm|pte|onnx)$", "", base) if base and (several or fits) else repo.split("/")[-1])
    return MODEL_NAMES.get(name.lower()) or name       # a repository that is not in the list, called like one that is


def model_size(name):
    """Billions of weights as the name gives them (0.6B, 270M, E2B), for the order light to heavy."""
    size = MODEL_SIZES.get(name)
    if size:
        return size
    match = re.search(r"(\d+(?:\.\d+)?)\s*([BM])\b", name, re.I)
    return float(match.group(1)) / (1000 if match.group(2).upper() == "M" else 1) if match else 1e9


def file_name(row):
    """The model file as its publisher names it (the Android runner puts the repo in front)."""
    name = row["model_file"]
    prefix = row["model_id"].replace("/", "_") + "_"
    if name.startswith(prefix) and len(name) > len(prefix):
        name = name[len(prefix):]
    return name or "/".join(row["model_id"].split("/")[2:])


# ---------------------------------------------------------------- bits

def bits_of(row, a=None):
    """The words for the bits a file stores the model at, and the class its rows are sorted by ({class: 4 / 8 / 16 / 'mixed' /
    None, text}). The words are the tables' own (render_leaderboard.bits_words), so no page says more of a file than another.
    a: arm_row's result for the runs of the number, which the words are asked of (row's last run where there is none).
    The class only sorts and pairs: from the file itself where models/file-bits.json has it, else from the label in the record."""
    words = judge.bits_words(a or {"model_sha256": row["_sha256"], "model_file": row["model_file"], "model_id": row["model_id"]})
    return {"class": _bits_class(row), "text": words}


def _bits_class(row):
    found = BITS_BY_SHA.get(row["_sha256"]) or BITS_BY_FILE.get((repo_of(row["model_id"]).lower(), file_name(row)))
    if found:
        groups = found.get("groups", {})
        body = groups.get("body") or {}
        parts = (str(body.get("width") or "?"),)
        average = body.get("bpw")
        return (int(parts[0]) if parts[0] in ("2", "3", "4", "8", "16") else
                4 if average and average < 5.6 else 8 if average and 7.4 <= average < 9.6 else "mixed")
    label = row["quantization"].lower()
    four = bool(re.search(r"int4|\bq4|4-?bit|w4|8da4w", label))
    eight = bool(re.search(r"int8|q8|8-?bit|w8", label.replace("8da4w", "")))
    if "unrecorded" in label or "as the file name says" in label or not (four or eight):
        name = file_name(row).lower()
        four, eight = bool(re.search(r"int4|q4|4bit|w4|i4", name)), bool(re.search(r"int8|q8|8bit|w8|i8", name))
    if four and eight and re.search(r"mixed|na8o8|\+", label):
        return "mixed"
    if four:
        return 4
    if eight:
        return 8
    return None
