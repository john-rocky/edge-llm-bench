"""Which Cloud project pays for a run on a lab phone, and which bucket its files go through.

Every command that starts such a run asks here before it asks the cloud for anything: ./bench matrix --ddp, profile --ddp,
autopilot and bisect, and the iPhone drivers in ios/ddp. The two values belong together: --project and --bucket, else
BENCH_CLOUD_PROJECT and BENCH_CLOUD_BUCKET (./bench cloud-week reads the same two), else the older names BENCH_DDP_PROJECT and
BENCH_DDP_BUCKET. The project that gcloud is set to never pays unasked: a run that names none ends here. The two names are
shown on a terminal only. What a paid run prints elsewhere is often kept, so it has $PROJECT and $BUCKET in their place
(hide_names), as every stored file has (scrub.nameless). The plan of a dry run has the names wherever it goes."""
import os
import re
import sys

import scrub

PAIRS = (("BENCH_CLOUD_PROJECT", "BENCH_CLOUD_BUCKET"), ("BENCH_DDP_PROJECT", "BENCH_DDP_BUCKET"))
PROJECT_PLACEHOLDER = "$PROJECT"    # the project's name in every stored file, and in a dry run that names none
ACCOUNT = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
HOW = ("Type: export BENCH_CLOUD_PROJECT=<Cloud project> BENCH_CLOUD_BUCKET=<bucket>, or add --project <Cloud project> "
       "--bucket <bucket>. <bucket> is the bucket's name, with or without gs:// in front.")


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
    if not billed:
        return f"Dry run, nothing is billed. The run itself is billed to {words}"
    os.environ["CLOUDSDK_CORE_PROJECT"] = args.project      # gcloud works for this project from here on, whatever it is set to
    return f"Billed to {words}"


def pair(project=None, bucket=None):
    """--project and --bucket, None for one that is not given -> (project, gs://<bucket>, words that name both and where each
    was read). A bucket is given by its name, with or without gs:// in front."""
    env, source, through = os.environ, "--project", "--bucket"
    if project is not None:     # the bucket that was exported with it, else one that was exported without a project
        names = next((n for owner in (project, None) for n in PAIRS if n[1] in env and (env.get(n[0]) or None) == owner), None)
    else:
        names = next((n for n in PAIRS if n[0] in env or n[1] in env), None)
        if names is None:
            raise Missing("BENCH_CLOUD_PROJECT is not set, and there is no --project. A run on a lab phone is billed, and the "
                          f"project gcloud is set to does not pay unasked. {HOW}")
        source = names[0]
        if source not in env:
            raise Missing(f"{source} is not set, and {names[1]} is. {HOW}")
        project = env[source]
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
    if re.search(r"[/\s]", project):
        raise NotNamed(f"{source} {project!r} is not a Cloud project id")
    if not re.fullmatch(r"gs://[^/\s]+(/\S+)?", url):
        raise NotNamed(f"{through} {bucket!r} is not <bucket> or gs://<bucket>, alone or with /<folder> behind it")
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


def nameless(text):
    """A text that gets published, without the exported project and bucket and without an account: a driver's first line names
    the first two, and a refusal of gcloud names the account."""
    for names in PAIRS:
        text = scrub.nameless(text, *((os.environ.get(name) or "").strip() for name in names))
    return ACCOUNT.sub("$ACCOUNT", text)
