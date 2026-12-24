#!/usr/bin/env python3
"""Who pays for a run on a lab phone: the rules of billing.py, and that every command that starts one asks nothing of the cloud
before a project is named. gcloud is a stand-in that is set to another project and writes down every call. No network."""
import argparse
import io
import json
import os
import pty
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
import billing  # noqa: E402

NAMES = [name for two in billing.PAIRS for name in two]
# a gcloud that is signed in, set to "another-project", and tells for which project it was asked
GCLOUD = """#!/bin/sh
echo "${CLOUDSDK_CORE_PROJECT:-another-project} $*" >> "%s"
case "$*" in
  "config get-value project") echo another-project ;;
  "auth print-access-token") echo made-up-token ;;
  *) echo "ERROR: (gcloud) this is a stand-in" >&2; exit 1 ;;
esac
"""


class Terminal(io.StringIO):
    def isatty(self):
        return True


def with_names(**given):
    """The environment with these of the four variables and no other of them, and no file of this computer."""
    return patch.dict(os.environ, {**{k: v for k, v in os.environ.items() if k not in NAMES + ["CLOUDSDK_CORE_PROJECT"]},
                                   "BENCH_LOCAL_PATHS": "/no-such-folder/local-paths.json", **given}, clear=True)


class Rules(unittest.TestCase):
    WEEK = {"BENCH_CLOUD_PROJECT": "p", "BENCH_CLOUD_BUCKET": "gs://b"}
    OLD = {"BENCH_DDP_PROJECT": "old", "BENCH_DDP_BUCKET": "gs://old-b"}

    def test_which_two_count(self):
        for env, options, project, bucket, read in (
                (self.WEEK, {}, "p", "gs://b", ("BENCH_CLOUD_PROJECT", "BENCH_CLOUD_BUCKET")),
                ({"BENCH_CLOUD_PROJECT": "p", "BENCH_CLOUD_BUCKET": "b/x/"}, {}, "p", "gs://b/x", ("BENCH_CLOUD_PROJECT", "BENCH_CLOUD_BUCKET")),
                ({**self.WEEK, **self.OLD}, {}, "p", "gs://b", ("BENCH_CLOUD_PROJECT", "BENCH_CLOUD_BUCKET")),
                (self.OLD, {}, "old", "gs://old-b", ("BENCH_DDP_PROJECT", "BENCH_DDP_BUCKET")),
                ({**self.WEEK, **self.OLD}, {"project": "q", "bucket": "c"}, "q", "gs://c", ("--project", "--bucket")),
                (self.WEEK, {"bucket": "gs://c"}, "p", "gs://c", ("BENCH_CLOUD_PROJECT", "--bucket")),
                # a bucket goes with the project it was exported with, and with no other
                (self.WEEK, {"project": "p"}, "p", "gs://b", ("--project", "BENCH_CLOUD_BUCKET")),
                (self.WEEK, {"project": "q"}, "q", "gs://q-devicerun", ("--project", "the default, no bucket is named")),
                ({**self.WEEK, **self.OLD}, {"project": "old"}, "old", "gs://old-b", ("--project", "BENCH_DDP_BUCKET")),
                ({"BENCH_DDP_BUCKET": "gs://b"}, {"project": "q"}, "q", "gs://b", ("--project", "BENCH_DDP_BUCKET")),
                ({"BENCH_CLOUD_BUCKET": "gs://b", **self.OLD}, {"project": "old"}, "old", "gs://old-b", ("--project", "BENCH_DDP_BUCKET")),
                ({"BENCH_CLOUD_BUCKET": "gs://b", **self.OLD}, {"project": "q"}, "q", "gs://b", ("--project", "BENCH_CLOUD_BUCKET")),
                ({"BENCH_CLOUD_PROJECT": "p"}, {}, "p", "gs://p-devicerun", ("BENCH_CLOUD_PROJECT", "the default, no bucket is named"))):
            with self.subTest(env=env, options=options), with_names(**env):
                given = {"project": None, "bucket": None, "dry_run": False, **options}
                args = argparse.Namespace(**given)
                with patch.object(sys, "stdout", Terminal()):
                    self.assertEqual(billing.who_pays(args), f"Billed to Cloud project {project} ({read[0]}). Files go through {bucket} ({read[1]}).")
                self.assertEqual((args.project, args.bucket), (project, bucket))
                with patch.object(sys, "stdout", io.StringIO()):    # a pipe or a file: where the names were read, not the names
                    self.assertEqual(billing.who_pays(argparse.Namespace(**given)), f"Billed to Cloud project $PROJECT ({read[0]}). Files go "
                                     f"through gs://$BUCKET{'/x' if bucket.endswith('/x') else ''} ({read[1]}).")
                self.assertEqual(os.environ["CLOUDSDK_CORE_PROJECT"], project)      # gcloud, started from here, works for it too

    def test_what_is_missing_is_said_and_nothing_is_guessed(self):
        for env, options, words in (
                ({}, {}, "BENCH_CLOUD_PROJECT is not set, and there is no --project"),
                ({"BENCH_CLOUD_BUCKET": "b"}, {}, "BENCH_CLOUD_PROJECT is not set, and BENCH_CLOUD_BUCKET is"),
                ({"BENCH_CLOUD_BUCKET": "b", **self.OLD}, {}, "BENCH_CLOUD_PROJECT is not set, and BENCH_CLOUD_BUCKET is"),
                ({"BENCH_CLOUD_PROJECT": "p", "BENCH_DDP_BUCKET": "b"}, {}, "BENCH_CLOUD_BUCKET is not set, and BENCH_DDP_BUCKET may be"),
                ({"BENCH_CLOUD_PROJECT": "", **self.OLD}, {}, "BENCH_CLOUD_"),
                ({"BENCH_CLOUD_PROJECT": "", "BENCH_CLOUD_BUCKET": "", **self.OLD}, {}, "BENCH_CLOUD_PROJECT is empty"),
                ({"BENCH_CLOUD_PROJECT": "p", "BENCH_CLOUD_BUCKET": ""}, {}, "BENCH_CLOUD_BUCKET is empty"),
                (self.WEEK, {"project": ""}, "--project is empty"),
                (self.WEEK, {"bucket": " "}, "--bucket is empty")):
            with self.subTest(env=env, options=options), with_names(**env):
                args = argparse.Namespace(**{"project": None, "bucket": None, "dry_run": False, **options})
                with self.assertRaises(billing.Missing) as said:
                    billing.who_pays(args)
                self.assertTrue(str(said.exception).startswith(words), said.exception)
                self.assertTrue(str(said.exception).endswith(billing.HOW), said.exception)
                self.assertIn("with or without gs://", billing.HOW)
                self.assertNotIn("CLOUDSDK_CORE_PROJECT", os.environ)
                args.dry_run = True     # a dry run needs none
                self.assertTrue(billing.who_pays(args).startswith(f"Dry run. No Cloud project named yet: {words}"))
                self.assertNotIn("CLOUDSDK_CORE_PROJECT", os.environ)

    def of_file(self, keys, **given):
        """The environment with these variables and this computer's file with these keys."""
        fh = tempfile.NamedTemporaryFile("w", suffix=".json")
        self.addCleanup(fh.close)
        fh.write(keys if isinstance(keys, str) else json.dumps(keys))
        fh.flush()
        return with_names(BENCH_LOCAL_PATHS=fh.name, **given)

    KEPT = {"cloud_project": "file-p", "cloud_bucket": "file-b/x", "page_host": "h"}

    def test_the_two_of_this_computers_own_file_come_last_and_together(self):
        for env, options, want in (({}, {}, ("file-p", "gs://file-b/x")), (self.WEEK, {}, ("p", "gs://b")), (self.OLD, {}, ("old", "gs://old-b")),
                                   ({}, {"project": "q", "bucket": "c"}, ("q", "gs://c")),
                                   # a project of its own takes no bucket from there
                                   ({}, {"project": "q"}, ("q", "gs://q-devicerun")), ({"BENCH_CLOUD_PROJECT": "p"}, {}, ("p", "gs://p-devicerun"))):
            with self.subTest(env=env, options=options), self.of_file(self.KEPT, **env):
                self.assertEqual(billing.pair(**options)[:2], want)
        with self.of_file(self.KEPT), self.assertRaisesRegex(billing.Missing, "^BENCH_CLOUD_PROJECT is not set"):
            billing.pair(bucket="c")    # nor does a bucket take the project
        with self.of_file({**self.KEPT, "cloud_bucket": "gs://file-b/"}):
            self.assertEqual(billing.pair()[1], "gs://file-b")

    def test_half_a_pair_or_a_broken_file_starts_nothing_and_shows_no_value(self):
        for keys, words, kind in (
                ({"cloud_project": "file-p"}, '"cloud_bucket" in ops/local-paths.json is missing, and the two belong together. ', billing.Missing),
                ({"cloud_bucket": "file-b"}, '"cloud_project" in ops/local-paths.json is missing, and the two belong together. ', billing.Missing),
                ({"cloud_project": "file-p", "cloud_bucket": " "}, '"cloud_bucket" in ops/local-paths.json is no name, ', billing.Missing),
                ({"cloud_project": 7, "cloud_bucket": "file-b"}, '"cloud_project" in ops/local-paths.json is no name, ', billing.Missing),
                ('{"cloud_project": "file-p', "ops/local-paths.json cannot be read (JSONDecodeError), ", billing.Missing),
                ("[]", "ops/local-paths.json cannot be read (AttributeError), ", billing.Missing),
                ({"cloud_project": "file/p", "cloud_bucket": "file-b"}, "cloud_project in ops/local-paths.json is not a Cloud project id", billing.NotNamed),
                ({"cloud_project": "file-p", "cloud_bucket": "s3://file-b"}, "cloud_bucket in ops/local-paths.json is not <bucket>", billing.NotNamed)):
            with self.subTest(keys=keys), self.of_file(keys), patch.object(sys, "stdout", io.StringIO()):
                with self.assertRaises(billing.NotNamed) as said:
                    billing.who_pays(argparse.Namespace(project=None, bucket=None, dry_run=False))
                self.assertIs(type(said.exception), kind)
                self.assertTrue(str(said.exception).startswith(words), said.exception)
                self.assertNotRegex(str(said.exception), "file.p|file-b")
                self.assertNotIn("CLOUDSDK_CORE_PROJECT", os.environ)
        with self.of_file({"page_host": "h"}), self.assertRaisesRegex(billing.Missing, "^BENCH_CLOUD_PROJECT is not set, and there is no --project"):
            billing.pair()

    def test_a_name_of_the_file_is_shown_on_a_terminal_only(self):
        for terminal in (False, True):
            for dry_run in (False, True):
                out = Terminal() if terminal else io.StringIO()
                with self.subTest(terminal=terminal, dry_run=dry_run), self.of_file(self.KEPT), patch.object(sys, "stdout", out), patch.object(sys, "stderr", out):
                    args = argparse.Namespace(project=None, bucket=None, dry_run=dry_run)
                    print(billing.who_pays(args))
                    print(json.dumps({"summary": {"project": args.project, "bucket": args.bucket}}))
                    print(f"gs://file-b/x/a: two copies failed in {args.project}", file=sys.stderr)
                project, bucket = ("file-p", "file-b") if terminal else ("$PROJECT", "$BUCKET")
                self.assertEqual(out.getvalue().splitlines(), [
                    ("Dry run, nothing is billed. The run itself is billed" if dry_run else "Billed") + f" to Cloud project {project} (cloud_project in "
                    f"ops/local-paths.json). Files go through gs://{bucket}/x (cloud_bucket in ops/local-paths.json).",
                    json.dumps({"summary": {"project": project, "bucket": f"gs://{bucket}/x"}}), f"gs://{bucket}/x/a: two copies failed in {project}"])
        with self.of_file(self.KEPT):
            self.assertEqual(billing.nameless("file-p: gs://file-b/x: some.one@example.com lacks a right"), "$PROJECT: gs://$BUCKET/x: $ACCOUNT lacks a right")
            self.assertEqual(billing.without_names("litert-lm@v0.21.0 in file-p"), "litert-lm@v0.21.0 in $PROJECT")
        with self.of_file("{"):
            self.assertEqual(billing.nameless("exit 1: no such file"), "exit 1: no such file")

    def test_a_bucket_with_and_without_gs(self):
        for name in ("b", "gs://b", "gs://b/"):
            for env, options in ((dict(self.WEEK, BENCH_CLOUD_BUCKET=name), {}), (dict(self.OLD, BENCH_DDP_BUCKET=name), {}), (self.WEEK, {"bucket": name})):
                with self.subTest(env=env, options=options), with_names(**env):
                    self.assertEqual(billing.pair(**options)[1], "gs://b")

    def test_a_name_that_is_none_ends_a_dry_run_too(self):
        for options, words in (({"project": "a/b"}, "--project 'a/b' is not a Cloud project id"), ({"project": "<your project>"}, "--project "),
                               ({"bucket": "gs://"}, "--bucket "), ({"bucket": "s3://b"}, "--bucket "), ({"bucket": "b c"}, "--bucket ")):
            for dry_run in (False, True):
                with self.subTest(options=options, dry_run=dry_run), with_names(**self.WEEK):
                    with self.assertRaises(billing.NotNamed) as said:
                        billing.who_pays(argparse.Namespace(**{"project": None, "bucket": None, "dry_run": dry_run, **options}))
                    self.assertNotIsInstance(said.exception, billing.Missing)
                    self.assertTrue(str(said.exception).startswith(words), said.exception)

    def test_a_dry_run_names_who_would_pay(self):
        with with_names(**self.WEEK):
            args = argparse.Namespace(project=None, bucket=None, dry_run=True)
            with patch.object(sys, "stdout", Terminal()):
                self.assertEqual(billing.who_pays(args), "Dry run, nothing is billed. The run itself is billed to Cloud project p "
                                                         "(BENCH_CLOUD_PROJECT). Files go through gs://b (BENCH_CLOUD_BUCKET).")
            self.assertEqual((args.project, args.bucket), ("p", "gs://b"))
            self.assertNotIn("CLOUDSDK_CORE_PROJECT", os.environ)

    def test_what_a_billed_run_prints(self):
        args = argparse.Namespace(project="my-project", bucket="gs://my-bucket/x")
        for out, project, bucket in ((io.StringIO(), "$PROJECT", "$BUCKET"), (Terminal(), "my-project", "my-bucket")):
            with self.subTest(terminal=out.isatty()), patch.object(sys, "stdout", out), patch.object(sys, "stderr", out):
                for _ in range(2):      # a second run of the same program
                    billing.hide_names(args)
                    print("session 1: operation projects/my-project/operations/1", flush=True)
                    print("gcloud storage cp a gs://my-bucket/x/a: exit 1", file=sys.stderr)
                self.assertEqual(out.getvalue(), 2 * (f"session 1: operation projects/{project}/operations/1\n"
                                                      f"gcloud storage cp a gs://{bucket}/x/a: exit 1\n"))

    def test_what_a_search_prints_itself(self):
        """bisect uploads and asks the lab in its own process, so the driver's lines are its own."""
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        self.addCleanup(sys.path.remove, sys.path[0])
        import engine_bisect
        for out, bucket in ((io.StringIO(), "$BUCKET"), (Terminal(), "my-bucket")):
            args = argparse.Namespace(project="my-project", bucket="my-bucket", dry_run=False)
            with self.subTest(terminal=out.isatty()), with_names(), patch.object(sys, "stdout", out), patch.object(sys, "stderr", out):
                engine_bisect.who_pays(args)
                print(f"uploading a (29 bytes) -> {args.bucket}/a", flush=True)
            self.assertEqual(out.getvalue().splitlines()[1:], [f"uploading a (29 bytes) -> gs://{bucket}/a"])

    def test_a_published_text_names_nobody(self):
        with with_names(BENCH_CLOUD_PROJECT="my-project", BENCH_CLOUD_BUCKET="gs://my-project-files/x", BENCH_DDP_PROJECT="older", BENCH_DDP_BUCKET=" "):
            self.assertEqual(billing.nameless("Billed to Cloud project my-project (BENCH_CLOUD_PROJECT). Files go through gs://my-project-files/x "
                                              "(BENCH_CLOUD_BUCKET). gcloud storage cp a b: exit 1: some.one@example.com lacks a right in older"),
                             "Billed to Cloud project $PROJECT (BENCH_CLOUD_PROJECT). Files go through gs://$BUCKET/x "
                             "(BENCH_CLOUD_BUCKET). gcloud storage cp a b: exit 1: $ACCOUNT lacks a right in $PROJECT")
        with with_names():
            self.assertEqual(billing.nameless("exit 1: no such file"), "exit 1: no such file")


class Commands(unittest.TestCase):
    """Each command that starts a paid run, as it is typed."""
    LAB = ["matrices/ddp-first-run.cells", "--ddp", "akita-35"]
    PAID = {
        "matrix": ["./bench", "matrix", *LAB],
        "autopilot": ["./bench", "autopilot", "--ddp", "akita-35"],
        "bisect, an answer": ["./bench", "bisect", "--good", "v0.20.0", "--bad", "v0.21.0", "--cells", LAB[0], "--row", "short-chat",
                              "--verdict", "text:contains=phone", "--route", "ddp:akita-35"],
        "bisect, a speed": ["./bench", "bisect", "--good", "v0.20.0", "--bad", "v0.21.0", "--cells", LAB[0], "--row", "short-chat",
                            "--metric", "decode", "--route", "ddp:akita-35"],
        "the Android driver": ["android/ddp/run_ddp.py", LAB[0], "--device", "akita-35"],
        "one iPhone row": ["ios/ddp/run_ddp_ios_lm.py", "--device", "iphone16pro-18-3", "--model-id", "litert-community/Qwen3-1.7B", "--backend", "gpu"],
        "an iPhone list": ["ios/ddp/run_ddp_ios_matrix.py", "matrices/ddp-iphone-first-v1.cells"],
        "the weekly run": ["./bench", "cloud-week", "--first", "--settings", "/no-such-folder/cloud-week.json"],
    }

    def typed(self, words, terminal=False, **given):
        """-> (exit code, lines on the screen, gcloud's calls). terminal: it is typed there; else its output goes into a file."""
        with tempfile.TemporaryDirectory() as tmp:
            calls = os.path.join(tmp, "calls")
            with open(os.path.join(tmp, "gcloud"), "w") as fh:
                fh.write(GCLOUD % calls)
            os.chmod(fh.name, 0o755)
            with with_names(BENCH_RAW_ROOT=os.path.join(tmp, "raw"), PATH=f"{tmp}:{os.environ['PATH']}", **given):
                if terminal and "CI" not in given:      # a person's terminal is no CI runner, also when this test runs on one
                    os.environ.pop("CI", None)
                ours, its = pty.openpty() if terminal else os.pipe()
                r = subprocess.Popen([sys.executable, *words], cwd=ROOT, stdin=subprocess.DEVNULL, stdout=its, stderr=its)
                os.close(its)
                said = b""
                try:
                    while more := os.read(ours, 65536):
                        said += more
                except OSError:     # so a terminal ends on Linux
                    pass
                os.close(ours)
                r.wait(120)
            self.assertFalse(os.path.exists(os.path.join(tmp, "raw")), "a run that nobody pays leaves no folder")
            asked = []
            if os.path.exists(calls):
                with open(calls) as fh:
                    asked = fh.read().splitlines()
        return r.returncode, [x for x in said.decode().splitlines() if x.strip()], asked

    def test_without_a_name_nothing_is_asked(self):
        for name, words in self.PAID.items():
            with self.subTest(command=name):
                code, lines, asked = self.typed(words)
                self.assertEqual(code, 2, lines)
                self.assertRegex(lines[-1], "BENCH_CLOUD_PROJECT is not set, and there is no --project"
                                 "|BENCH_CLOUD_PROJECT and BENCH_CLOUD_BUCKET are not set, and there is no .*cloud-week.json")
                self.assertIn("with or without gs:// in front", lines[-1])
                self.assertEqual(asked, [])     # gcloud's own project is not even looked up

    def test_a_dry_run_says_that_none_is_named_yet(self):
        for name in ("matrix", "the Android driver"):
            with self.subTest(command=name):
                _, lines, asked = self.typed([*self.PAID[name], "--dry-run"])
                self.assertTrue(any(x.startswith("Dry run. No Cloud project named yet: BENCH_CLOUD_PROJECT is not set") for x in lines), lines[:8])
                self.assertEqual(asked, [])

    def test_the_first_lines_name_who_pays(self):
        """The variables of the weekly run count for every command, whatever gcloud is set to. In a file the names are left out."""
        for name in ("matrix", "the Android driver", "bisect, an answer", "autopilot"):
            for terminal, project, bucket in ((True, "my-project", "gs://my-bucket"), (False, "$PROJECT", "gs://$BUCKET")):
                with self.subTest(command=name, terminal=terminal):
                    _, lines, asked = self.typed([*self.PAID[name], "--dry-run"], terminal, BENCH_CLOUD_PROJECT="my-project", BENCH_CLOUD_BUCKET="my-bucket")
                    said = next((n for n, x in enumerate(lines) if f"Cloud project {project} (BENCH_CLOUD_PROJECT). Files go through {bucket} "
                                                                   "(BENCH_CLOUD_BUCKET)." in x), None)
                    self.assertIsNotNone(said, lines[:8])
                    self.assertLess(said, 6, lines[:8])
                    self.assertEqual(asked, [])

    def test_names_that_were_typed_stay_off_a_kept_output(self):
        """Paid runs whose output goes into a file. Each stops at something that is not there, before it asks the cloud."""
        names, no_app = ["--project", "my-project", "--bucket", "gs://my-bucket"], ["--archive", "/no-such-folder/app.zip"]
        for name, words in (("matrix", self.PAID["matrix"]), ("profile", ["./bench", "profile", "no-such-row", "--ddp", "akita-35"]),
                            ("the Android driver", self.PAID["the Android driver"]), ("one iPhone row", self.PAID["one iPhone row"] + no_app),
                            ("an iPhone list", self.PAID["an iPhone list"] + ["--archives-dir", "/no-such-folder"])):
            with self.subTest(command=name):
                code, lines, asked = self.typed([*words, *names], BENCH_ANDROID_BIN_DIR="/no-such-folder")
                self.assertNotEqual(code, 0, lines)
                self.assertTrue(any("$PROJECT" in x for x in lines), lines)
                self.assertEqual([x for x in lines if "my-project" in x or "my-bucket" in x], [])
                self.assertEqual(asked, [])
        code, lines, asked = self.typed([*self.PAID["matrix"], *names], terminal=True, BENCH_ANDROID_BIN_DIR="/no-such-folder")
        self.assertTrue(any(x.startswith("$ ") and "--project=my-project" in x for x in lines), lines)

    def test_doctor_says_who_pays(self):
        for named, status, said in (({}, "warn", "BENCH_CLOUD_PROJECT is not set, and there is no --project. "),
                                    ({"BENCH_CLOUD_PROJECT": "a/b"}, "FAIL", "BENCH_CLOUD_PROJECT 'a/b' is not a Cloud project id"),
                                    ({"BENCH_CLOUD_PROJECT": "my-project"}, "ok", "Cloud project $PROJECT (BENCH_CLOUD_PROJECT). Files go through ")):
            with self.subTest(named=named):
                _, lines, asked = self.typed(["./bench", "doctor", "--platform", "ddp"], **named)
                line = next((x.split(None, 3) for x in lines if " who pays " in x), None)
                self.assertIsNotNone(line, lines)
                self.assertEqual((line[0], line[3][:len(said)]), (status, said))
                self.assertEqual(asked, ["another-project auth print-access-token"])

    def test_the_weekly_run_names_them_on_a_terminal_and_nowhere_else(self):
        words, names = [*self.PAID["the weekly run"], "--dry-run"], dict(BENCH_CLOUD_PROJECT="my-project", BENCH_CLOUD_BUCKET="my-bucket")
        code, lines, asked = self.typed(words, terminal=True, **names)
        self.assertEqual(lines[0], "Dry run, nothing is billed. The run itself is billed to Cloud project my-project (BENCH_CLOUD_PROJECT). "
                                   "Files go through gs://my-bucket (BENCH_CLOUD_BUCKET).")
        self.assertFalse([x for x in lines[1:] if "my-project" in x or "my-bucket" in x])
        self.assertEqual(self.typed(words, terminal=True, **{**names, "BENCH_CLOUD_BUCKET": "gs://my-bucket"})[1][0], lines[0])
        self.assertEqual(self.typed(words, terminal=True)[1][0], "Dry run. No Cloud project named yet")
        for where in ({}, {"terminal": True, "CI": "true"}):        # a file, and a CI runner that has a terminal
            code, lines, asked = self.typed(words, **where, **names)
            self.assertTrue(lines)
            self.assertFalse([x for x in lines if "my-project" in x or "my-bucket" in x])


if __name__ == "__main__":
    unittest.main()
