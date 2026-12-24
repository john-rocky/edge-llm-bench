"""Which Cloud project pays for a run on a lab phone, and which bucket its files go through.

Every command that starts such a run asks here before it asks the cloud for anything: ./bench matrix --ddp, profile --ddp,
autopilot and bisect, and the iPhone drivers in ios/ddp. The two values belong together: --project and --bucket, else
BENCH_CLOUD_PROJECT and BENCH_CLOUD_BUCKET (./bench cloud-week reads the same two), else the older names BENCH_DDP_PROJECT and
BENCH_DDP_BUCKET, else "cloud_project" and "cloud_bucket" in ops/local-paths.json: that file is this computer's own, git never
carries it, and a run that a timer starts has no other place for them. The project that gcloud is set to never pays unasked: a
run that names none ends here. The two names are shown on a terminal only. Output that goes elsewhere is often kept, so it has
$PROJECT and $BUCKET in their place, as every stored file has (scrub.nameless). A dry run keeps names given explicitly or exported."""
import json
import os
import re
import sys

import scrub

PAIRS = (("BENCH_CLOUD_PROJECT", "BENCH_CLOUD_BUCKET"), ("BENCH_DDP_PROJECT", "BENCH_DDP_BUCKET"))
PROJECT_PLACEHOLDER = "$PROJECT"    # the project's name in every stored file, and in a dry run that names none
FILE = "ops/local-paths.json"
KEYS = ("cloud_project", "cloud_bucket")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ACCOUNT = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
HOW = ("Type: export BENCH_CLOUD_PROJECT=<Cloud project> BENCH_CLOUD_BUCKET=<bucket>, or add --project <Cloud project> "
       "--bucket <bucket>. <bucket> is the bucket's name, with or without gs:// in front. For runs that a timer starts, write both into "
       f'{FILE}: "cloud_project" and "cloud_bucket".')


class NotNamed(Exception):
    """It is not certain who pays. The text says what is wrong and what to type."""


class Missing(NotNamed):
    """A value is not there yet. A dry run goes on without it."""


def who_pays(args, billed=None):
    """The first line of a command. args: its options project, bucket and dry_run. The first two are filled in; in a dry run
    that names no project they stay as they are. billed: whether this run costs something, when not every run without
    --dry-run does."""
    billed = not args.dry_run if billed is None else billed
    try:
        args.project, args.bucket, words = pair(args.project, args.bucket)
    except Missing as why:
        if billed:
            raise
        return f"Dry run. No Cloud project named yet: {why}"
    if FILE in words:       # nobody typed them, so nobody expects them in the lines of a dry run either
        hide_names(args)
    if not billed:
        return f"Dry run, nothing is billed. The run itself is billed to {words}"
    os.environ["CLOUDSDK_CORE_PROJECT"] = args.project      # gcloud works for this project from here on, whatever it is set to
    return f"Billed to {words}"


def of_file():
    """(project, bucket) as this computer's own file names them, None when it names neither. One without the other, or a file that cannot
    be read, is said and not made up for: the other half would come from a place that belongs to another project. No message holds a value.
    BENCH_LOCAL_PATHS: another file, for a test."""
    try:
        with open(os.environ.get("BENCH_LOCAL_PATHS") or os.path.join(ROOT, *FILE.split("/")), encoding="utf-8") as fh:
            keys = json.load(fh)
        two = tuple(keys.get(key) for key in KEYS)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, AttributeError) as why:
        raise Missing(f"{FILE} cannot be read ({type(why).__name__}), and nothing else names the project that pays. {HOW}") from None
    if two == (None, None):
        return None
    for key, name in zip(KEYS, two):
        if not isinstance(name, str) or not name.strip():
            raise Missing(f'"{key}" in {FILE} is {"missing" if name is None else "no name"}, and the two belong together. {HOW}')
    return two


def pair(project=None, bucket=None):
    """--project and --bucket, None for one that is not given -> (project, gs://<bucket>, words that name both and where each
    was read). A bucket is given by its name, with or without gs:// in front."""
    env, source, through, kept = os.environ, "--project", "--bucket", None
    if project is not None:     # the bucket that was exported with it, else one that was exported without a project
        names = next((n for owner in (project, None) for n in PAIRS if n[1] in env and (env.get(n[0]) or None) == owner), None)
    else:
        names = next((n for n in PAIRS if n[0] in env or n[1] in env), None)
        kept = of_file() if names is None and bucket is None else None      # both from there, or none
        if names is None and not kept:
            raise Missing("BENCH_CLOUD_PROJECT is not set, and there is no --project. A run on a lab phone is billed, and the "
                          f"project gcloud is set to does not pay unasked. {HOW}")
        source = names[0] if names else f"{KEYS[0]} in {FILE}"
        if names and source not in env:
            raise Missing(f"{source} is not set, and {names[1]} is. {HOW}")
        project = env[source] if names else kept[0]
    if kept:
        through, bucket = f"{KEYS[1]} in {FILE}", kept[1]
    if bucket is None:
        others = [n[1] for n in PAIRS if n[1] in env]
        if names and names[1] in env:
            through, bucket = names[1], env[names[1]]
        elif others and source != "--project":
            raise Missing(f"{names[1]} is not set, and {others[0]} may be a bucket of another project than {source}. {HOW}")
        else:
            through, bucket = "the default, no bucket is named", f"gs://{project}-devicerun"
    for name, value in ((source, project), (through, bucket)):
        if not value.strip():
            raise Missing(f"{name} is empty. {HOW}")
    url = (bucket if "://" in bucket else f"gs://{bucket}").rstrip("/")
    typed = (lambda value: "") if kept else (lambda value: f" {value!r}")
    if re.search(r"[/\s]", project):
        raise NotNamed(f"{source}{typed(project)} is not a Cloud project id")
    if not re.fullmatch(r"gs://[^/\s]+(/\S+)?", url):
        raise NotNamed(f"{through}{typed(bucket)} is not <bucket> or gs://<bucket>, alone or with /<folder> behind it")
    shown = (project, url) if sys.stdout.isatty() else (PROJECT_PLACEHOLDER, scrub.nameless(url, project, url))
    return project, url, f"Cloud project {shown[0]} ({source}). Files go through {shown[1]} ({through})."


class Nameless:
    """A pipe or a file that a run prints into."""

    def __init__(self, out, *names):
        self.out, self.names = out, names

    def write(self, text):
        return self.out.write(scrub.nameless(text, *self.names))

    def __getattr__(self, name):
        return getattr(self.out, name)


def hide_names(args):
    """From here on this program prints the project and the bucket on a terminal only: its plan, its errors, all of it."""
    for name in ("stdout", "stderr"):
        out = getattr(sys, name)
        out = out.out if isinstance(out, Nameless) else out
        setattr(sys, name, out if out.isatty() else Nameless(out, args.project, args.bucket))


def without_names(text):
    """A text without the project and the bucket, wherever a run of this computer that names none itself reads them."""
    try:
        kept = of_file()
    except NotNamed:
        kept = None     # no run starts with them
    for two in (*((os.environ.get(name) or "" for name in names) for names in PAIRS), kept or ("", "")):
        text = scrub.nameless(text, *(name.strip() for name in two))
    return text


def nameless(text):
    """A text that gets published, without the project and the bucket and without an account: a driver's first line names
    the first two, and a refusal of gcloud names the account."""
    return ACCOUNT.sub("$ACCOUNT", without_names(text))
