"""Describe PATH or hf:ORG/REPO/PATH, or find files for ORG/NAME."""
import hashlib, json, re, sys
from collections import Counter, namedtuple
from functools import cache
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import model_bits as mb
import fetch
from read_lists import read

SWITCH = "Template uses enable_thinking."
API = mb.HUB + "/api/models"
# Requests to the Hub for one model, pieces of one file (some headers lie all over it), files of a kind read in vain.
MOST, SPREAD, VAIN = 200, 400, 4
Found = namedtuple("Found", "model_entry taken others left_out")
ERRORS = mb.UNREADABLE + (OSError, ArithmeticError, AttributeError, RuntimeError)
FORMS = (
    r"gguf|mlx|litert(?:[-_.]?lm)?|pte|executorch|onnx(?:[-_.]genai)?|coreai|bnb|awq|gptq|autoround|dwq|mnn|mlc|ov|exl[23]|"
    r"quantized|dynamic|[0-9]+bit|(?:u?int|b?fp|f)\d+|w\d+a\d+|i?q\d+(?:[_-](?:0|1|k(?:_[sml])?|xs|nl))?")
SIGNS = {"gguf": b"GGUF", "litertlm": b"LITERTLM", "pte": b"....ET12",
         "onnx": rb"\x08[\x01-\x7f]\x12", "coreai": b"ML\xefR"}
SKIP = {"draft model": "draft(?:er)?|mtp|dflash|assistant", "projector": "mmproj|projector", "adapter": "adapter|lora",
        "chip-specific file": r"sm\d{4}|mt\d{4}|tensor[_-]?g\d|google_tensor|qualcomm|snapdragon|mediatek|npu|qnn|intel"}

def bits_of(answer, kind=None):
    widths = sorted((int(w), share) for w, share in answer["groups"]["body"]["widths"].items())
    width = next((w for w, share in widths if share >= .1), None)
    if not width:
        raise ValueError("no width holds a tenth of the body")
    digits = 4 if kind == "onnx" else 2
    words = ", ".join(f"{w} bit {share:.{digits}f}" for w, share in widths)
    bpw = answer["bpw"] if kind == "onnx" else f"{answer['bpw']:.1f}"
    return str(4 if width <= 4 else 8 if width <= 8 else width), f"{words}; {bpw} bits per weight"

def page(url, look):
    data = fetch.page(url) if look is None else getattr(look, "page", look)(url)
    data = json.loads(data) if isinstance(data, bytes) else data
    if isinstance(data, dict) and "error" in data:
        raise ValueError(data["error"])
    return data

class Source(mb.HubFile):
    path = look = None      # a file of this computer; a stand-in for the Hub's answers
    asked, most = 0, float("inf")

    def _part(self, run):
        first, last = run
        if self.path is None:
            return self.look(self.url, first, last - 1)
        with self.path.open("rb") as stream:
            stream.seek(first)
            return stream.read(last - first)

    def _get(self, spans):
        # Neighbours come in one answer: on the Hub a question costs more than its bytes.
        runs = []
        for start, end in spans:
            if runs and runs[-1][1] == start:
                runs[-1][1] = end
            else:
                runs.append([start, end])
        self.asked += len(runs)
        if self.asked > self.most:
            raise Unread("not read, its header lies all over the file")
        # The reader's own connections stay open and several work at a time: its hundreds of pieces cost the Hub one question.
        own = self.path is None and self.look is None
        parts = super()._get([tuple(run) for run in runs]) if own else map(self._part, runs)
        for (first, last), data in zip(runs, parts):
            yield from (data[start - first:end - first] for start, end in spans if first <= start and end <= last)

def relation(info):
    tags = [t.split(":", 2)[1:] for t in info.get("tags", []) if t.startswith("base_model:") and t.count(":") == 2]
    if tags:
        return tags[0] if len(tags) == 1 else ("multiple", "")
    card = (info.get("cardData") or {}).get("base_model") or ""
    return "", card[0] if isinstance(card, list) and len(card) == 1 else card

def parents(info):
    """The models that one was made from, as its own page says."""
    card = (info.get("cardData") or {}).get("base_model") or []
    return {t.rsplit(":", 1)[1] for t in info.get("tags", []) if t.startswith("base_model:")} | set([card] if isinstance(card, str) else card)

def extra_word(repo, base):
    """The first word of a repository's name that neither the base nor a form accounts for. The whole name, where it only is not the
    base's: a part of it is missing. Or None."""
    org, title = repo.split("/")
    maker, name = base.split("/")
    rest, matched = re.subn(rf"(?<![a-z0-9])(?:{re.escape(maker)}[-_.])?{re.escape(name)}(?![a-z0-9])",
                            "-", title, count=1, flags=re.I)
    rest = re.sub(rf"(?<![a-z0-9])(?:{re.escape(org)}|{FORMS})(?![a-z0-9])", "-", rest, flags=re.I)
    words = re.findall("[^-_.]+", rest)
    ours = re.findall("[^-_.]+", base.lower().replace("/", "-"))
    return next((w for w in words if w.lower() not in ours), title if words or not matched else None)

def config_of(info, names, ask, folder="", file="config.json"):
    path = folder + file
    root = f"{mb.HUB}/{info['id']}/resolve/{info.get('sha') or 'main'}/"
    return ask(quote(path), root) if path in names else {}

def original(info, ask):
    types = (info.get("safetensors") or {}).get("parameters")
    if types:
        return set(types) <= {"BF16", "F16", "F32", "F64"}
    names = {s["rfilename"] for s in info.get("siblings", [])}
    if not any("/" not in n and n.endswith(".safetensors") for n in names):
        return False
    config = config_of(info, names, ask)
    return isinstance(config, dict) and "quantization" not in config

def kind_of(name, head=b""):
    ext = Path(name).suffix[1:].lower()
    fallback = "coreai" if ext in ("aimodel", "aimodelc", "mlirb") else ext or "unknown"
    return next((k for k, pattern in SIGNS.items() if re.match(pattern, head, re.S)), fallback)

GENAI = fetch.GENAI
PROVIDERS = {"cpu": "onnxruntime-genai", "cuda": "onnxruntime-genai-cuda",
             "webgpu": "onnxruntime-genai-ep-webgpu", "dml": "onnxruntime-genai-directml"}

def made_for(decoder, folder):
    options = decoder.get("session_options", {}).get("provider_options", [])
    if not isinstance(options, list) or not all(isinstance(o, dict) and o for o in options):
        raise ValueError(f"Invalid provider options {options}")
    if options:
        providers = {p for option in options for p in option}
        if unknown := providers - PROVIDERS.keys():
            raise Unread(f"{folder} is made for {', '.join(sorted(unknown))}. Only {', '.join(PROVIDERS)} run here.")
        return [dict(processor="cpu" if p == "cpu" else "gpu", runtime=PROVIDERS[p])
                for p in sorted(providers)]
    name = Path(folder).name.lower()
    if name.startswith("cpu"):
        return [dict(processor="cpu", runtime=PROVIDERS["cpu"])]
    if name.startswith("gpu"):
        return [dict(processor="gpu")]

def entry(what, model, kind, note=""):
    stem = Path(what).name if what.endswith("/") else Path(what).stem
    extra = re.sub(re.escape(model.split("/")[-1]), "", stem, count=1, flags=re.I).strip("-_. ")
    return dict(id=f"{model}/{kind}/{extra or stem}", model=model, kind=kind, note=note,
                facts={}, public=False, also=[], **{"from": what, "mark": "name:" + what.removeprefix("hf:")})

def access(repo):
    return f"private or gated repository. Ask for access at {mb.HUB}/{repo} and set HF_TOKEN"

def describe(what, look=None, known=None):
    row = _describe(str(what), look, lambda url: page(url, look), known=known)
    return row, row.pop("note")

def _describe(what, look, get, info=None, known=None, most=Source.most, form=None):
    """known: mark -> the entry of a list, whose bits are taken instead of reading the file again."""
    repo, rev, prefix, model, notes, root = "", "", "", "", [], None
    kind, fields, config, how = kind_of(what.rstrip("/")), {}, {}, ""
    try:
        if what.startswith("hf:"):
            org, project, *parts = what[3:].split("/")
            repo, name = org + "/" + project, "/".join(parts).rstrip("/")
            model = repo
            if not name:
                what = "hf:" + repo + "/"
            info = info or get(f"{API}/{repo}?blobs=true")
            if info.get("private") or info.get("gated"):
                raise ValueError(access(repo))
            how, parent = relation(info)
            rev, model = info.get("sha"), parent if how == "quantized" else repo
            all_files = {s["rfilename"]: s for s in info["siblings"]}
            folder = not name or what.endswith("/") or any(n.startswith(name + "/") for n in all_files)
            prefix = name + "/" if name and folder else ""
            files = {n[len(prefix):]: s for n, s in all_files.items() if n.startswith(prefix)}
        else:
            path = Path(what).expanduser().absolute()
            folder, name = path.is_dir(), path.name
            root = path if folder else path.parent
            paths = root.rglob("*") if folder else root.iterdir()
            files = {p.relative_to(root).as_posix(): {} for p in paths if p.is_file()}
        what = what.rstrip("/") + "/" if folder else what
        if not files or (not folder and name not in files):
            raise ValueError("file or folder not found")
        def size(n):
            return (root / n).stat().st_size if root else files[n]["size"]
        @cache
        def source(n):
            src = Source(repo, prefix + n, rev or "main", size(n))
            src.look, src.most, src.path = look, most, root / n if root else None
            src.span = 16 if n.lower().endswith(".gguf") and src.size > 8_000_000 else 1
            return src
        def document(n):
            return json.loads((root / n).read_text(encoding="utf-8")) if root else get(source(n).url)
        templates = {}
        def digest(n):
            side = folder and n in ("tokenizer_config.json", "chat_template.jinja")
            if root and not side:
                return fetch._sum(root / n)         # of this part alone, also where a file lies in several
            sha = (files[n].get("lfs") or {}).get("sha256") or ""
            if re.fullmatch("[0-9a-f]{64}", sha):
                return sha
            if root or size(n) <= 20_000_000:
                data = source(n).read(0, size(n))
                if side:
                    templates[n] = data.decode("utf-8", "replace")
                return hashlib.sha256(data).hexdigest()
        weights, core = [], False
        # A configuration without any graph leaves an MLX folder what it is.
        genai = folder and GENAI in files and form in (None, "onnx") and (
            any(n.endswith(".onnx") for n in files) or not any(n.endswith(".safetensors") for n in files))
        if genai:
            kind = "onnx"
            decoder = fetch.genai_decoder(document(GENAI), files)
            if not decoder:
                raise ValueError("genai_config.json does not name a decoder file in this folder")
            graph = decoder["filename"]
            if places := made_for(decoder, what):
                fields["made_for"] = places
            if "config.json" in files:
                config = document("config.json")
            elif repo and "config.json" in all_files:
                config = get(f"{mb.HUB}/{repo}/resolve/{rev or 'main'}/config.json")
            else:
                config = None
            body, beside, result = fetch.genai_members(files, graph, source(graph), size, config)
        else:
            body, beside = fetch.folder_members(files, form) if folder else (mb.shard_names(name, files), [])
            weights = [n for n in body if n.endswith(".safetensors")]
            core = folder and any(n.endswith("main.mlirb") for n in body)
            if kind == "onnx" or folder and not (weights or core) and any(n.endswith(".onnx") for n in files):
                kind = "onnx"
                raise ValueError("give the folder containing genai_config.json")
        fields["bytes"] = sum(map(size, body))
        aliases = ["name:" + what.removeprefix("hf:")]
        if rev:
            fields["revision"] = rev
            aliases.insert(0, f"rev:{repo}@{rev}" + ("/" + name if name else ""))
        sums = {n: digest(n) for n in body + beside}
        if genai:
            if repo:
                aliases.extend("name:" + what[3:] + n for n in sums)
                if rev:
                    aliases.extend(f"rev:{repo}@{rev}/{prefix}" + n for n in ["", *sums])
            if sums[graph]:
                aliases.append("sha256:" + sums[graph])
        # Only use bytes already needed for the digest. A Hub checksum costs no template request.
        template = templates.get("chat_template.jinja")
        if not template and "tokenizer_config.json" in templates:
            try:
                template = json.loads(templates["tokenizer_config.json"]).get("chat_template")
            except (ValueError, AttributeError):
                pass
        if all(sums.values()):
            if genai:
                aliases.sort()
            aliases.insert(0, "sha256:" + mb.content_key(sums))
        fields.update(mark=aliases[0], also=aliases[1:] if repo or genai else [], public=bool(repo))
        listed = known(aliases[0]) if known else None
        if listed and "bits" in listed.get("facts", {}):
            fields.update(facts={"bits": listed["facts"]["bits"]}, make_up=listed.get("make_up", ""))
            return {**entry(what, model, listed["kind"]), **fields}
        src = None if folder else source(name)
        if weights and not core:
            config = document("config.json") if "config.json" in files else {}
            kind = "mlx" if "quantization" in config else "safetensors"
        elif core or src:
            kind = "coreai" if core else kind_of(name, src.read(0, min(8, src.size)))
        if kind == "gguf" and src:
            drafts = [n for n in files if n != name and n.lower().endswith(".gguf") and exclusion(n) == "draft model"]
            if drafts:
                notes.append("Possible draft model alongside: " + ", ".join(drafts))
            _, kv = mb.gguf_facts(mb.Cursor(src))
            template = kv.get("tokenizer.chat_template")
            match = re.search(r"(?:^|huggingface\.co/)([\w.-]+/[\w.-]+)", kv.get("general.base_model.0.repo_url", ""))
            told = match[1] if match else model
            # A conversion copies this field from the page of the model it converts. There it is what that model was made from, and no other model.
            if how and told != model:
                try:
                    told = model if told in parents(info if model == repo else get(f"{API}/{model}?blobs=true")) else told
                except ERRORS:
                    pass        # the header is all that there is
            model = told
            arch = kv.get("general.architecture", "")
            if arch.endswith("-assistant"):
                notes.append("draft model beside the main file")
            elif arch in ("dflash", "eagle3"):      # layers for one model too, and an engine has to be told by another word
                notes.append("draft model of another kind")
            elif kv.get(arch + ".nextn_predict_layers"):
                notes.append("draft model inside")
            result = mb.read_gguf([source(n) for n in mb.shard_names(name, files)])
        elif kind == "litertlm" and src:
            if any("mtp_drafter" in str(s["items"]).lower() for s in mb.litertlm_sections(src)):
                notes.append("draft model inside")
            result = mb.read_litertlm(src)
        elif kind == "mlx" and "quantization" in config:
            index = document(mb.MLX_INDEX) if folder and mb.MLX_INDEX in files else None
            result = mb.read_mlx(config, [source(n) for n in mb.mlx_shards(files)] if folder else [src], index)
        elif kind == "onnx":
            if not genai:
                fields["public"] = False
                raise ValueError("give the folder containing genai_config.json")
            if result is None:
                raise ValueError(mb.NO_CONFIG)
        elif (kind == "pte" and src) or (kind == "coreai" and root and folder):
            if src and mb.pte_recipe(name) not in files:
                raise ValueError(mb.NO_RECIPE)
            recipe = document(mb.pte_recipe(name)) if src else None
            cfg = document("config.json") if root and "config.json" in files else None
            if repo:
                base = recipe["checkpoint"]
                cfg = get(f"{mb.HUB}/{base['hf_repo']}/resolve/{base['revision']}/config.json")
            if not cfg:
                raise ValueError("supply the base config.json locally")
            result = mb.read_pte(src, recipe, cfg) if src else mb.read_coreai(path, cfg)
        else:
            raise ValueError(f"cannot read {kind} weights")
        if isinstance(template, str) and re.search(r"\benable_thinking\b", template):
            notes.append(SWITCH)
        width, words = bits_of(result, kind)
        fields.update(facts={"bits": width}, make_up=words)
    except ERRORS as error:
        notes.append(str(error) if isinstance(error, Unread) else
                     f"{what}:1: {error}. Check the path and access, then retry.")
    return {**entry(what, model, kind, " ".join(notes)), **fields}

def exclusion(name):
    for reason, pattern in SKIP.items():
        if re.search(rf"(?<![a-z])(?:{pattern})(?![a-z])", name, re.I):
            return reason
    if (part := re.search(r"-(\d+)-of-\d+\.", name)) and int(part[1]) > 1:
        return "later part of a split file"

UNNAMED = "ONNX files not named by a genai_config.json"

def order(n):
    """Plain 4 and 8 bit first, then mixes named after them. Q2_K is a shorter name than Q4_K_M, and its 3 bits count as 4."""
    plain, mixed = re.search(r"(?:q|int|wi)[48](?:_0)?\.", n, re.I), re.search(r"(?:q|int|wi)[48](?!\d)", n, re.I)
    return 0 if plain else 1 if mixed else 2, len(n), n

def candidates(info, skipped, ask):
    paths, names = {}, {item["rfilename"] for item in info.get("siblings", [])}
    for n in sorted(names):
        kind = kind_of(n)
        if kind == "onnx":
            continue
        if (kind not in SIGNS and kind != "safetensors") or re.search("imatrix|tokenizer", n, re.I):
            continue
        if reason := exclusion(n):
            skipped[reason] += 1
        elif n.endswith((".safetensors", "main.mlirb")):
            paths[n.removesuffix(Path(n).name)] = "mlx" if kind == "safetensors" else kind
        else:
            paths[n] = kind
    skipped[UNNAMED] = sum(n.lower().endswith(".onnx") for n in names)
    for n in sorted(paths, key=order):
        if paths[n] == "mlx":
            config = config_of(info, names, ask, n)
            if "quantization" not in (config or {}):
                if config is not None and n + GENAI not in names:
                    skipped["the original weights"] += 1
                continue
        yield f"hf:{info['id']}/{n}", paths[n]

def genai_candidates(info, skipped, ask):
    names = {item["rfilename"] for item in info.get("siblings", [])}
    graphs = {n for n in names if n.lower().endswith(".onnx")}
    folders = [n.removesuffix(GENAI) for n in names if n == GENAI or n.endswith("/" + GENAI)]
    for folder in sorted(folders, key=order):
        config = config_of(info, names, ask, folder, GENAI)
        try:
            decoder = fetch.genai_decoder(config, names, folder)
        except ValueError as error:
            skipped[str(error)] += 1
            graphs = {n for n in graphs if not n.startswith(folder)}
            continue
        if decoder:
            graph = folder + decoder["filename"]
            graphs.discard(graph)
            if reason := exclusion(graph):
                skipped[reason] += 1
            else:
                yield f"hf:{info['id']}/{folder}", "onnx"
        elif config is not None:
            skipped["genai_config.json without its decoder"] += 1
    skipped[UNNAMED] = len(graphs)

class RequestLimit(Exception):
    pass

class Unread(ValueError):
    """Not a fault of the file: only too dear to read in a search."""

def find(model, look=None, publishers=(), known=None):
    taken, others, left, won, vain = [], [], [], set(), Counter()
    calls = iter(range(MOST))
    def count():
        if next(calls, None) is None:
            raise RequestLimit
    @cache
    def get(url):
        count()
        return page(url, look)
    def ask(path, root=API):
        try:
            return get(root + path)
        except ERRORS as error:
            left.append(f"{root}{path}:1: {error}. Check Hub access and retry.")
    def detail(repo):
        return ask(f"/{repo}?blobs=true")
    first = detail(model)
    if not first:
        near = ask("?search=" + quote(model.split("/")[-1]) + "&limit=5&sort=downloads&direction=-1")
        if near is not None:
            names = ", ".join(i["id"] for i in near[:5])
            left.append(f"{model}:1: No public model found. Try {names or 'ORG/NAME'}.")
        return Found(None, taken, others, left)
    how, parent = relation(first)
    base = first["id"]
    if how == "quantized" and parent:
        word = extra_word(base, parent)
        if not word or word == base.split("/")[1] or not original(first, ask):
            base = parent
        else:
            # Its own files must carry the same base as the search.
            first = dict(first, tags=[])
    maker, name = base.split("/")
    note = f"{model} is a conversion of {base}." if base != first["id"] else ""
    model_entry = dict(id=name.lower(), label=name, base=base, link=mb.HUB + "/" + base, note=note)
    priority = [p.lower() for p in (maker, *publishers)]
    repos = {base: detail(base) or {"id": base}, first["id"]: first}
    def rank(repo):
        org = repo.split("/")[0].lower()
        return priority.index(org) if org in priority else len(priority), -repos[repo].get("downloads", 0), repo
    queries = [f"filter=base_model:quantized:{base}"] + [f"author={quote(p)}&search={quote(name)}"
                                                        for p in dict.fromkeys((maker, *publishers))]
    reports = []
    def searches():
        # Leave the remaining request budget to GenAI after all other formats have had their turn.
        later = []
        for query in queries:
            for info in ask(f"?{query}&limit=100&full=true&sort=downloads&direction=-1") or []:
                repos.setdefault(info["id"], info)
        for repo in sorted(repos, key=rank):
            info, skipped, word = repos[repo], Counter(), extra_word(repo, base)
            if repo != base and not word and not relation(info)[0] and "cardData" not in info:
                info = detail(repo) or info
            how, parent = relation(info)
            if word == repo.split("/")[1] and (how, parent) == ("quantized", base) and repo.split("/")[0].lower() in priority:
                word = None         # Nemotron-3-Nano-4B-GGUF of NVIDIA-Nemotron-3-Nano-4B-BF16: its page says so
            unrelated = parent != base or how not in ("", "quantized")
            if repo != base and unrelated and how in ("", "quantized") and not word and repo.split("/")[0].lower() in priority:
                word = f"its page names {parent or 'no base'}"
            elif repo != base and (unrelated or (word and repo.split("/")[0].lower() not in priority)):
                why = "different base model" if parent != base else how if unrelated else "different model name"
                left.append(f"{repo}: {why}" + (f" ({word})" if word else ""))
                continue
            if info.get("private") or info.get("gated"):
                left.append(f"{repo}:1: {access(repo)}.")
                continue
            yield info, word, skipped, candidates(info, skipped, ask)
            reports.append((len(left), repo, skipped))
            if any(s["rfilename"].endswith(GENAI) for s in info.get("siblings", [])):
                later.append((info, word, skipped, genai_candidates(info, skipped, ask)))
        yield from later
    try:
        for info, word, skipped, files in searches():
            repo = info["id"]
            for what, kind in files:
                full = all((kind, b) in won for b in ("4", "8"))
                if word or full or (kind != "onnx" and vain[kind] == VAIN):
                    why = ("both widths already taken" if full else f"not read, {VAIN} others of this kind brought no new width"
                           ) if not word else word if word.startswith("its page") else f"unknown word {word}"
                    others.append(entry(what, name.lower(), kind, why))
                    continue
                if any("size" not in s for s in info["siblings"]) and not (info := detail(repo)):
                    break
                count()
                row = _describe(what, look, get, info, known, SPREAD, kind)
                # Folders of one width for different providers are separate choices.
                form = row["kind"]
                if form == "onnx":
                    form = form, tuple(p.get("runtime", p["processor"]) for p in row.get("made_for", []))
                key = form, row["facts"].get("bits")
                if not row["public"]:
                    left.append(row["note"])
                elif re.search("draft model (beside|of another kind)", row["note"]):
                    skipped["draft model"] += 1
                elif row["model"] not in (repo, base):
                    left.append(f"{what}: different base model ({row['model']})")
                else:
                    row.update(id=name.lower() + row["id"][len(row["model"]):], model=name.lower())
                    if key[1] in ("4", "8") and key not in won:
                        won.add(key)
                        # Identical exports can carry different processor hints in their folder names.
                        if kind == "onnx" and (same := next((f for f in taken if f["mark"] == row["mark"]), None)):
                            if same.get("made_for") and row.get("made_for"):
                                same["made_for"].extend(row["made_for"])
                            else:
                                same.pop("made_for", None)
                            same["also"] = sorted(set(same["also"] + row["also"]))
                            continue
                        taken.append(row)
                    else:
                        vain[kind] += 1
                        if width := key[1]:
                            row["note"] += " Same width already taken." if key in won else f" {width} bits is outside 4 and 8."
                        others.append(row)
    except RequestLimit:
        left.append(f"{model}:1: Search stopped after {MOST} requests. Try hf:ORG/REPO/PATH for a specific file.")
    for index, repo, skipped in reversed(reports):
        left[index:index] = [f"{repo}: {n} {reason}" for reason, n in skipped.items() if n]
    return Found(model_entry, taken, others, left)

def main(arg):
    lists = read()
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", arg) or Path(arg).exists():
        row, note = describe(arg, known=lists.file_of)
        return print(json.dumps(row), note)
    found = find(arg, publishers=tuple(lists.get("publishers", {})), known=lists.file_of)
    if found.model_entry:
        print(json.dumps(found.model_entry))
    for row in found.taken:
        print(row["kind"], row["facts"]["bits"], f"{row['bytes']/1e6:.1f} MB", row["from"][3:])
    for i, row in enumerate(found.others[:15], 1):
        print(i, row["from"][3:], row["note"])
    if len(found.others) > 15:
        print("and", len(found.others) - 15, "more")
    reasons = Counter()
    for line in found.left_out:
        reason = line if ":1:" in line else line.partition(": ")[2].partition(" (")[0]
        count, _, rest = reason.partition(" ")
        reasons[rest if count.isdigit() else reason] += int(count) if count.isdigit() else 1
    for reason, count in reasons.items():
        print(count, reason)

if __name__ == "__main__":
    try:
        main(sys.argv[1]) if len(sys.argv) == 2 else sys.exit("find_files.py:1: Give ORG/NAME or a file path.")
    except ValueError as error:
        sys.exit(str(error))
