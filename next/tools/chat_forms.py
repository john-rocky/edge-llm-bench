#!/usr/bin/env python3
"""Write a model's one-question chat forms from its tokenizer repository, and whether it thinks when its template is told nothing."""
import argparse
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import fetch
import read_lists

MODELS = HERE / "lists/models.jsonl"


def source(base, folder):
    if folder and (repo := folder / base.replace("/", "_")).is_dir():
        folder = repo

    def get(name):
        if folder:
            path = folder / name
            return path.read_bytes() if path.is_file() else None
        try:
            return fetch.look(f"{fetch.HUB}/{base}/resolve/main/{name}")
        except ValueError as error:
            if "HTTP 404." not in str(error):
                raise
            return None

    config = json.loads(get("tokenizer_config.json") or b"{}")
    if not isinstance(config, dict):
        raise ValueError("Use a JSON object in tokenizer_config.json")
    template = (get("chat_template.jinja") or b"").decode("utf-8") or config.get("chat_template")
    if not isinstance(template, str) or not template:
        raise ValueError(f'{base} has no chat template. Supply chat_template.jinja or tokenizer_config.json with "chat_template"')
    return template, config


def render(env, text, config):
    """The chat forms, and the form that the template gives when it is told nothing: thinking (True), plain (False) or neither (None)."""
    template = env.from_string(text)
    tokens = {k: v.get("content") if isinstance(v, dict) else v for k, v in config.items() if k.endswith("_token")}
    def said(**words):
        # Every letter of it, the first token of the text too: a program that reads bare text adds none by itself.
        return template.render(messages=[dict(role="user", content="{prompt}")], add_generation_prompt=True, tools=None, **words, **tokens)
    forms = {key: said(enable_thinking=key == "thinking") for key in ("plain", "thinking")}
    read_lists.check_chat(forms)
    if forms["plain"] == forms["thinking"]:
        return forms["plain"], None
    return forms, {forms["plain"]: False, forms["thinking"]: True}.get(said())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("models", nargs="+", metavar="MODEL")
    parser.add_argument("--check", action="store_true", help="compare without writing")
    parser.add_argument("--from", dest="folder", type=Path, help="read local files, one ORG_NAME folder per repository")
    args = parser.parse_args(argv)
    try:
        from jinja2 import TemplateError
        from jinja2.sandbox import ImmutableSandboxedEnvironment
    except ImportError:
        print("chat_forms.py:1: missing Jinja. Run python3 -m pip install jinja2", file=sys.stderr)
        return 2
    env = ImmutableSandboxedEnvironment(trim_blocks=True, lstrip_blocks=True, extensions=["jinja2.ext.loopcontrols"])
    at = f"{MODELS}:1"
    try:
        lines = MODELS.read_bytes().splitlines(keepends=True)
        wanted = dict.fromkeys(args.models)
        changed = False
        for n, line in enumerate(lines, 1):
            if not line.strip() or line.lstrip().startswith(b"#"):
                continue
            at = f"{MODELS}:{n}"
            model = json.loads(line)
            key = model["id"]
            if key not in wanted:
                continue
            del wanted[key]
            if not model.get("base"):
                raise ValueError(f'{key} has no repository. Add "base":"ORG/NAME"')
            chat, itself = render(env, *source(model["base"], args.folder))
            untold = itself is not None and "itself" not in model.get("thinking", {})       # what a person found out stays
            if model.get("chat") != chat or untold:
                changed = True
                if args.check:
                    print(f"{at}: {key} chat differs. Run python3 next/tools/chat_forms.py {key}", file=sys.stderr)
                else:
                    model["chat"] = chat
                    if untold:
                        model["thinking"] = {"itself": itself, **model.get("thinking", {})}
                    ending = line[len(line.rstrip(b"\r\n")):]
                    lines[n - 1] = json.dumps(model, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + ending
        at = f"{MODELS}:1"
        if wanted:
            raise ValueError(f'unknown model {next(iter(wanted))}. Use an id from models.jsonl')
        if changed and not args.check:
            read_lists._replace(MODELS, b"".join(lines))
        return int(changed and args.check)
    except (OSError, ValueError, TemplateError, KeyError, TypeError) as error:
        print(f"{at}: {str(error).rstrip('.')}. Check the model and its template.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
