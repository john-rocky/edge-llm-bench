"""Look for compatible Mac helpers on the Hub for drafters.py find."""

from collections import defaultdict
from contextlib import contextmanager
from datetime import date
from difflib import SequenceMatcher
from http.client import HTTPException
import json
import re
import sys
from urllib.error import HTTPError
from urllib.parse import urlencode

from bench_common import HELPER_PROGRAMS, atomic_write
import model_bits
import model_files
import model_list


def mlx_target(drafters, program, kind):
    if not kind:
        return True
    if program == "mlx-swift":
        return kind in drafters.SWIFT_QWEN or kind in drafters.SWIFT_LFM
    return kind in drafters.VLM_ROLLBACK or any(kind in targets for targets in drafters.VLM_MTP_TARGETS.values())


def write_rows(path, columns, rows):
    with atomic_write(path, encoding="utf-8") as fh:
        for row in (columns, *rows):
            print(*row, sep="\t", file=fh)


def card_text(repo):
    with model_bits.open_hub(f"{model_bits.HUB}/{repo}/raw/main/README.md") as answer:
        return answer.read().decode("utf-8", "replace")


def publish(drafters, sources):
    rows = {(row[0], row[1]): row for _, row in drafters.tsv_rows(drafters.WORDS_FILE, drafters.WORD_COLUMNS)}
    changed = False
    for pair, address in sources.items():
        if pair not in rows or rows[pair][2] != "published":
            rows[pair] = [*pair, "published", date.today().isoformat(), address, ""]
            changed = True
    if changed:
        write_rows(drafters.WORDS_FILE, drafters.WORD_COLUMNS, rows.values())
        drafters.load_words.cache_clear()


HELPER_WORD = r"mtp|dspark|dflash2?(?:-b[0-9]+)?|assistant|draft(?:er)?|eagle[23]?|speculat(?:ive(?:[-_]decoding)?|or)"
FORMAT_WORD = r"gguf|mlx|safetensors|[1-9]\d?-?bit|(?:bf|f|fp|mxfp|nvfp|int)\d+|oq\d+(?:\.5)?[eh]?|i?q\d+(?:_[0-9ksml]+)*"
HELPER_SUFFIX = rf"(?:[-_.](?:{HELPER_WORD}|{FORMAT_WORD}))+$"


def helper_name(repo, base):
    return bool(re.search(rf"[-_.](?:{HELPER_WORD})(?:[-_.]|$)", repo.split("/")[-1], re.I)
                and model_files.same_model(repo, base, HELPER_SUFFIX))


def owner(repo):
    return repo.partition("/")[0]


def search_cards(**query):
    # One paged listing covers all helper words. Sibling names save a request for each GGUF repo.
    fields = {"expand[]": ["sha", "siblings", "downloads"]}
    return model_bits.hub_pages("models?" + urlencode(dict(query, limit=1000, **fields), doseq=True))


def readme(repo):
    try:
        with model_bits.open_hub(f"{model_bits.HUB}/{repo}/raw/main/README.md") as fh:
            return fh.read().decode("utf-8", "replace")
    except HTTPError as exc:
        if exc.code != 404:
            raise
        return ""


COUNTS = {
    "mlx-vlm": ("blockSize", "draft-block-size", 2),
    "llama.cpp": ("draftMax", "(?:spec-draft-n-max|draft-max)", 1),
}


def settings(program, repo, page, saved=None):
    if program == "litert-lm":
        adaptive = any(re.search(r"\badaptive\b", line, re.I) and re.search("mtp|draft|speculat", line, re.I)
                       for line in page.splitlines())
        return {"mode": "adaptive"} if adaptive else {}
    field, flag, minimum = COUNTS[program]
    values = {int(n) for n in re.findall(rf"--{flag}(?:\s+|=)(\d+)\b", page)}
    if len(values) > 1:
        action = f"keeping {saved} from the table" if saved else "leaving it out"
        print(f"{repo}: different values for {field} {sorted(values)}, {action}", file=sys.stderr)
    if len(values) == 1 and (value := values.pop()) >= minimum:
        return {field: value}
    return {field: saved} if saved else {}


def gguf_spec(values, location):
    if location != "beside":
        return
    arch = values.get("general.architecture", "")
    if arch == "dflash":
        if values.get("dflash.conv_kernel_size") or values.get("dflash.selector_rank"):
            return "draft-dflash2"
        # Early DSpark exports name the variant only in general.name.
        if (values.get("dflash.has_confidence_head") or values.get("dflash.sample_from_anchor")
                or re.search(r"\bdspark\b", values.get("general.name", ""), re.I)):
            return "draft-dspark"
    elif arch.endswith("-assistant") or model_bits.draft_layers(values):
        return "draft-mtp"


class Search:
    """Answers live for one start, including failures shared by several files or programs."""

    def __init__(self, drafters, table, bits):
        self.drafters, self.table, self.bits = drafters, table, bits
        self.cache, self.cards, self.sources = {}, {}, {}
        self.by_base = {}
        self.failed = self.bits_changed = False
        self.unavailable = set()
        self.extras = defaultdict(list)
        for extra in drafters.extra_ggufs(table):
            self.extras[extra["model"]].append(extra)
        self.accounts = {owner(f["repo"]) for m in drafters.tracked_models().values() for f in m["files"]}
        self.asked = set()
        # Take a snapshot so the order of the files cannot change the preference.
        self.preferred, self.numbers = defaultdict(set), defaultdict(set)
        for mid, program, target, key, entry in drafters.registrations(table):
            repo, name = self.address(program, target, key, entry)
            self.accounts.update((owner(target), owner(repo)))
            self.preferred[mid, program].add(repo)
            if program in COUNTS and (number := entry.get(COUNTS[program][0])):
                self.numbers[mid, program, repo, name].add(number)

    def address(self, program, target, key, entry):
        if entry["where"] == "inside":
            return target, key
        return self.drafters.gguf_address(target, key) if program == "llama.cpp" else (key, "")

    def reject(self, candidate, why, rank=1):
        # Prefer evidence from the file over a guess based on its name.
        if self.named and rank > self.rank:
            self.rank, self.reason = rank, f"{candidate} — {why}"

    def explain(self, base):
        if not self.reason and self.searched:
            names = [repo for repo in self.cards if re.search(HELPER_WORD, repo.split("/")[-1], re.I)
                     and not helper_name(repo, base)]
            if names:
                name = model_files.norm(base.split("/")[-1])

                def similarity(repo):
                    stem = re.sub(HELPER_SUFFIX, "", repo.split("/")[-1], flags=re.I)
                    return SequenceMatcher(None, name, model_files.norm(stem)).ratio()

                self.reject(max(names, key=similarity), "name does not match")
        accounts = "Asked " + ", ".join(sorted(self.asked)) if self.searched else "No accounts asked"
        return f"{accounts}. {self.reason or 'No matching helper name.'}"

    def read(self, fn, *args):
        key = fn, args
        if key not in self.cache:
            try:
                self.cache[key] = fn(*args)
            except (OSError, HTTPException) as exc:     # an answer that ends early is the second kind
                print("Could not read", *args, exc, file=sys.stderr)
                self.failed = True
                self.cache[key] = exc if isinstance(exc, OSError) else ConnectionError(str(exc))
        result = self.cache[key]
        if isinstance(result, OSError):
            raise result
        return result

    def update_languages(self, reread):
        rules = self.drafters
        rows = rules.language_rows()
        updates = {}
        for mid in sorted(rules.registered_models(self.table)):
            if not reread and mid in rows:
                continue
            base = rules.tracked_models()[mid]["base"]
            with self.checking({"repo": base}, "model card"):
                card = self.read(model_bits.hub_json, f"models/{base}?expand=cardData")
                if not isinstance(card, dict) or "error" in card:
                    raise ValueError("No model card returned")
                languages = (card.get("cardData") or {}).get("language")
                # Some cards name the languages only in their text.
                named = "ja" in (languages or ()) or "japanese" in self.read(card_text, base).casefold()
                japanese = "yes" if named else "no" if languages else "no list"
                updates[mid] = [mid, japanese, date.today().isoformat(), f"{model_bits.HUB}/{base}"]
        if updates:
            rows.update(updates)
            write_rows(rules.LANGUAGES_FILE, rules.LANGUAGE_COLUMNS, rows.values())
            rules.load_languages.cache_clear()

    def accounts_for(self):
        self.asked = self.accounts | {owner(m["base"]) for m in self.drafters.tracked_models().values()}
        for account in sorted(self.asked):
            try:
                for card in search_cards(author=account):
                    self.cards[card["id"]] = card
            except OSError as exc:
                self.failed = True
                self.unavailable.add(account)
                print(f"Could not read {account}: {exc}", file=sys.stderr)

    def repositories(self, base):
        self.searched = True
        if not self.by_base:
            self.accounts_for()
        if base not in self.by_base:
            self.by_base[base] = [repo for repo in self.cards if helper_name(repo, base)]
        return self.by_base[base]

    def header(self, repo, name, revision, size):
        values, location = self.drafters.helper_header(model_bits.HubFile(repo, name, revision, size), name)
        if location is None and model_bits.draft_layers(values):
            self.reject(name, "no .nextn. tensors", 3)
        return values, location

    def listed_head(self, f):
        return self.read(self.header, f["repo"], f["file"], f["revision"], f["bytes"])

    def reread(self, f):
        values, found = self.listed_head(f)
        bits = self.bits.get(f["sha256"])
        if bits is None:
            return found
        before = bits.copy()
        bits.update(model_bits.gguf_dimensions(values))
        if found == "inside":
            bits["helper"] = found
        else:
            bits.pop("helper", None)
        self.bits_changed |= bits != before
        return found

    def draft_config(self, repo):
        commit, files = self.read(model_bits.hub_files, repo)
        return model_bits.repo_json(repo, revision=commit, info=files["config.json"])

    def mlx_record(self, repo):
        commit, files = self.read(model_bits.hub_files, repo)
        return self.drafters.mlx_record(repo, commit, model_files.weights_of("", files), files)

    def candidates(self, program, f, repos):
        """Read only as far down a group as the first file that fits."""
        options = []
        gguf = program == "llama.cpp"
        width = self.drafters.gguf_bits(f["file"]) if gguf else None
        for repo in repos:
            card = self.cards.get(repo, {})
            if "siblings" in card and not any(self.possible(s["rfilename"], repo, f["repo"], gguf) for s in card["siblings"]):
                if repo != f["repo"]:
                    self.reject(repo, "no matching GGUF file name" if gguf else "no MLX weight tensors", 0)
                continue
            _, files = self.read(model_bits.hub_files, repo)
            if gguf:
                for name, info in files.items():
                    if not self.possible(name, repo, f["repo"], True):
                        continue
                    distance = self.drafters.gguf_distance(name, width)
                    options.append((distance, info["size"], repo, name))
            else:
                try:
                    weights = model_files.weights_of("", files)
                except ValueError:
                    self.reject(repo, "no usable weight tensors")
                    continue
                options.append((0, sum(w["size"] for w in weights.values()), repo, ""))
        for _, _, repo, name in sorted(options):
            try:
                result = self.beside(program, f, repo, name)
            except model_bits.UNREADABLE as exc:
                reason = " ".join(str(exc).splitlines())
                self.reject(name or repo, reason, 2 if isinstance(exc, self.drafters.DimensionMismatch) else 1)
                continue
            if result:
                return result

    def possible(self, name, repo, target, gguf):
        if not gguf:
            return name.endswith(".safetensors") and "/" not in name
        if not re.fullmatch(r"[\w.-]+\.gguf", name) or re.search("mmproj|imatrix", name, re.I):
            return False
        if repo == target:
            return re.search(HELPER_WORD, name, re.I)
        # A whole model in an MTP repo is not a standalone helper. Standalone MTP layers have the mtp- prefix.
        return ("mtp" not in repo.split("/")[1].lower() or not self.drafters.gguf_bits(name) or name.startswith("mtp-")
                or re.search("dspark|assistant|dflash", repo + "/" + name, re.I))

    def beside(self, program, f, repo, name):
        rules = self.drafters
        target = self.bits.get(f["sha256"], {})
        if program != "llama.cpp":
            rules.check_mlx_address(f["repo"], repo)
            draft = self.read(self.draft_config, repo)
            if target.get("model_type"):
                rules.mlx_kinds(target["model_type"], draft, program)
            rules.check_mlx(self.read(model_bits.repo_json, f["repo"], "config.json", f["revision"]), draft, program)
            return repo, self.read(self.mlx_record, repo)
        key = name if repo == f["repo"] else f"{repo}/{name}"
        rules.gguf_address(f["repo"], key)
        revision, files = self.read(model_bits.hub_files, repo)
        info = files[name]
        values, location = self.read(self.header, repo, name, revision, info["size"])
        spec = gguf_spec(values, location)
        if not spec:
            return self.reject(key, "no compatible helper architecture")
        if "embedding_length" not in target:
            target = model_bits.gguf_dimensions(self.listed_head(f)[0])
        for field, value in model_bits.gguf_dimensions(values).items():
            if field in target and target[field] != value:
                label = "embedding length" if field == "embedding_length" else "vocabulary size"
                return self.reject(key, f"{label} {value} differs from {target[field]}", 2)
        entry = rules.file_entry(program, "beside", revision, info["sha256"], info["size"])
        entry["specType"] = spec
        rules.check_gguf(entry, f["repo"], key)
        return key, entry

    def record(self, mid, program, f, key, entry, downloads=None):
        target = f["repo"]
        old = self.table.get(program, {}).get(target, {}).get(key, {})
        repo, name = self.address(program, target, key, entry)
        entry = entry.copy()
        if "first" in old:
            entry["first"] = old["first"]
        if program != "mlx-swift":
            numbers = self.numbers[mid, program, repo, name]
            saved = next(iter(numbers)) if len(numbers) == 1 else None
            try:
                page = self.read(readme, repo)
            except OSError:
                # Keep the proven helper and retry the page even if the weights stay the same.
                entry["readmePending"] = True
                page = ""
            entry.update(self.read(settings, program, repo, page, saved))
        # A single repo can hold different models, or several widths of one model.
        if program == "llama.cpp" and entry["where"] == "beside" and (not old or "targets" in old):
            entry["targets"] = sorted(set(old.get("targets", [])) | {f["file"]})
        if entry == old:
            return
        count = entry.get("draftMax", entry.get("blockSize", entry.get("mode", "default")))
        file = (target + "/" + f["file"]).rstrip("/")
        helper = "inside" if entry["where"] == "inside" else key
        self.reported = True
        if downloads is not None:
            print("review", mid, program, file, helper, count, "downloads", downloads)
            return
        print(mid, program, file, helper, count)
        self.table.setdefault(program, {}).setdefault(target, {})[key] = entry
        path = f"{repo}/blob/main/{name}" if name else repo
        self.sources.setdefault((mid, program), f"{model_bits.HUB}/{path}")

    def inside_entry(self, f):
        return self.drafters.file_entry(f["runtime"], "inside", f["revision"], f["sha256"], f["bytes"])

    @contextmanager
    def checking(self, f, key):
        try:
            yield
        except OSError:
            pass  # read already reported the failure
        except model_bits.UNREADABLE as exc:
            print(f["repo"], key, exc, file=sys.stderr)
            self.failed = True

    def renew(self, mid, program, f, key, old):
        repo, name = self.address(program, f["repo"], key, old)
        pending = old.get("readmePending")
        missing = "was replaced by a file without a helper. Take it out of models/drafters.json."
        if old["where"] == "inside" and not old.get("model"):
            if old["sha256"] != f["sha256"] and self.bits.get(f["sha256"], {}).get("helper") != "inside":
                if self.reread(f) != "inside":
                    raise ValueError(missing)
            entry = self.inside_entry(f)
        else:
            if not pending and self.cards.get(repo, {}).get("sha") == old["revision"]:
                return
            if name:
                revision, files = self.read(model_bits.hub_files, repo)
                info = files[name]
                if not pending and info["sha256"] == old["sha256"]:
                    return
            if old["where"] == "inside":
                # Follow unlisted GGUFs added by hand.
                if self.read(self.header, repo, name, revision, info["size"])[1] != "inside":
                    raise ValueError(missing)
                entry = dict(self.drafters.file_entry(program, "inside", revision, info["sha256"], info["size"]), model=mid)
            else:
                choice = self.beside(program, f, repo, name)
                if not choice:
                    return
                _, entry = choice
        if pending or old["sha256"] != entry["sha256"]:
            self.record(mid, program, f, key, entry)

    def choose(self, m, program, f):
        mid, target, name = m["id"], f["repo"], f["file"]
        entries = self.table.get(program, {}).get(target, {})
        registered = [(key, e) for key, e in entries.items() if key == name or self.drafters.applies(e, name)]
        if registered:
            for key, old in registered:
                with self.checking(f, key):
                    self.renew(mid, program, f, key, old)
            return True
        if program in ("llama.cpp", "litert-lm") and f.get(
                "reread_helper", self.bits.get(f["sha256"], {}).get("helper")) == "inside":
            self.record(mid, program, f, name, self.inside_entry(f))
            return True
        if program == "litert-lm":
            return False
        repos = self.repositories(m["base"])
        groups = [({owner(target)}, []), ({owner(m["base"])}, []), (self.accounts, [])]
        for repo in repos:
            if repo != target:
                for accounts, group in groups:
                    if owner(repo) in accounts:
                        group.append(repo)
                        break
        if program == "llama.cpp":
            groups.insert(0, (set(), [target]))
        preferred = self.preferred[mid, program]
        for accounts, group in groups:
            if self.unavailable & accounts:
                return False
            for known in (True, False):
                choices = [repo for repo in group if (repo in preferred) == known]
                if choices and (choice := self.candidates(program, f, choices)):
                    self.record(mid, program, f, *choice)
                    return True
        return False

    def review(self, m, gaps):
        cards = {card["id"]: card for card in search_cards(filter="base_model:" + m["base"])}
        if "mlx-vlm" in gaps:
            for repo in self.repositories(m["base"]):
                cards.setdefault(repo, self.cards[repo])
        counts, tried = defaultdict(int), defaultdict(int)
        for card in sorted(cards.values(), key=lambda c: (-c.get("downloads", 0), c["id"])):
            repo = card["id"]
            known = owner(repo) in self.accounts or owner(repo) == owner(m["base"])
            if not helper_name(repo, m["base"]):
                continue
            # Look at the three most downloaded repositories for each helper word.
            word = re.search(HELPER_WORD, repo.split("/")[1], re.I)[0].lower()
            if not known:
                if tried[word] >= 3:
                    continue
                tried[word] += 1
            self.cards[repo] = card
            for program, files in gaps.items():
                if counts[program] == 3:
                    continue
                for f in files:
                    entries = self.table.get(program, {}).get(f["repo"], {})
                    if repo in entries or known and not (program == "mlx-vlm" and entries):
                        continue
                    try:
                        choice = self.candidates(program, f, [repo])
                    except OSError:
                        break
                    if choice:
                        self.record(m["id"], program, f, *choice, downloads=card.get("downloads", 0))
                        counts[program] += 1
                        break
            if all(counts[p] == 3 for p in gaps):
                break

    def model(self, m, reread, named):
        self.named, self.reason, self.rank = named, "", -1
        self.searched = self.reported = False
        found_any = False
        files = defaultdict(list)
        for f in map(model_list.mac_content, m["files"]):
            with self.checking(f, f["file"]):
                if reread and f["runtime"] in ("litert-lm", "llama.cpp"):
                    f = dict(f, reread_helper=self.reread(f))
                files[f["runtime"]].append(f)
        gaps = {}
        for program in HELPER_PROGRAMS:
            targets = files[program]
            if program.startswith("mlx"):
                targets = [f for f in files["mlx-swift"]
                           if mlx_target(self.drafters, program, self.bits.get(f["sha256"], {}).get("model_type"))]
            found = False
            if program == "llama.cpp":
                for extra in self.extras[m["id"]]:
                    found = True
                    with self.checking(extra, extra["file"]):
                        self.renew(m["id"], program, extra, extra["file"], extra)
            for f in targets:
                try:
                    found |= self.choose(m, program, f)
                except OSError:
                    continue
            found_any |= found
            if targets and not found and program != "litert-lm":
                gaps[program] = targets
            elif found and program == "mlx-vlm" and self.preferred[m["id"], program]:
                gaps[program] = targets
        if gaps:
            try:
                self.review(m, gaps)
            except OSError as exc:
                print("Could not search", m["base"], exc, file=sys.stderr)
                self.failed = True
        if named and not (found_any or self.reported):
            if not self.searched and not self.reason:
                self.reason = "No helper inside the listed files." if files["litert-lm"] else "No supported target architecture."
            print(m["id"], "has no helper.", self.explain(m["base"]))


def find_helpers(args, drafters):
    models = drafters.tracked_models()
    if args.models:
        try:
            selected = [models[mid] for mid in dict.fromkeys(args.models)]
        except KeyError as exc:
            raise ValueError(f"Unknown model {exc}.") from None
    else:
        selected = (m for m in models.values() if not m.get("retired"))
    search = Search(drafters, drafters.load_table(drafters.TABLE), json.loads(model_files.BITS_FILE.read_text()))
    for m in selected:
        search.model(m, args.reread, bool(args.models))
    if args.write:
        if search.bits_changed:
            model_files.keep_bits(search.bits)
        if search.sources:
            drafters.save_table(search.table)
            drafters.inside_models.cache_clear()
            publish(drafters, search.sources)
        search.update_languages(args.reread)
    return int(search.failed)
