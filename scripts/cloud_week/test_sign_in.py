#!/usr/bin/env python3
"""scripts/cloud_week/sign_in.sh against a gcloud and a gh that only remember, and the workflow that signs in with it. No
account, no network, nothing is made.

    python3 scripts/cloud_week/test_sign_in.py
"""
import os
from pathlib import Path
import re
import subprocess
import tempfile
import textwrap
import unittest

SCRIPT = Path(__file__).resolve().with_name("sign_in.sh")
ROOT = SCRIPT.parents[2]
WORKFLOW, CALLER = ROOT / ".github/workflows/cloud-week.yml", ROOT / "docs/examples/weekly-phones.yml"
NAMES = {"PROJECT": "made-up-project", "BUCKET": "gs://made-up-bucket", "REPOSITORY": "made-up/repository"}
CHANGES = re.compile(r" (create|create-oidc|delete|set|add-iam-policy-binding|remove-iam-policy-binding) ")
GCLOUD = r'''#!/bin/sh
echo "gcloud $*" >> "$STATE/calls"
only=$(cat "$STATE/fails" 2>/dev/null) || only=nothing
case "$*" in ($only) echo "ERROR: PERMISSION_DENIED: made up" >&2; exit 1 ;; esac
text= member=
for a in "$@"; do case $a in (--description=*) text=${a#*=} ;; (--member=*) member=${a#*=} ;; esac; done
read_it() { cat "$STATE/$1" 2>/dev/null || { echo "ERROR: (gcloud) NOT_FOUND: made up" >&2; exit 1; }; }
take() { grep -vF "$member" "$STATE/$1" > "$STATE/rest"; mv "$STATE/rest" "$STATE/$1"; }
gone() { text=$(read_it "$1") || exit 1; printf '%s\t%s\n' "$(echo "$text" | cut -f1)" "$2" > "$STATE/$1"; }
case "$*" in
("services list"*) cat "$STATE/services" ;;
("projects describe"*) echo 123456789012 ;;
("projects get-iam-policy"*) echo '{"etag": "x"}'; cat "$STATE/rights-project" ;;
("storage buckets get-iam-policy"*) echo '{"etag": "x"}'; cat "$STATE/rights-bucket" ;;
("projects add-iam-policy-binding"*) echo "$member" >> "$STATE/rights-project" ;;
("storage buckets add-iam-policy-binding"*) echo "$member" >> "$STATE/rights-bucket" ;;
("projects remove-iam-policy-binding"*) take rights-project ;;
("storage buckets remove-iam-policy-binding"*) take rights-bucket ;;
("iam workload-identity-pools describe"*) read_it "pool-$4" ;;
("iam workload-identity-pools create"*) printf '%s\tACTIVE\n' "$text" > "$STATE/pool-$4" ;;
("iam workload-identity-pools delete"*) gone "pool-$4" DELETED ;;
("iam service-accounts describe"*) read_it "account-${4%%@*}" ;;
("iam service-accounts create"*) echo "$text" > "$STATE/account-$4" ;;
("iam service-accounts delete"*) read_it "account-${4%%@*}" && rm "$STATE/account-${4%%@*}" ;;
("iam roles describe"*) read_it "role-$4" ;;
("iam roles create"*) printf '%s\t\n' "$text" > "$STATE/role-$4" ;;
("iam roles delete"*) gone "role-$4" True ;;
esac
'''
GH = r'''#!/bin/sh
echo "gh $*" >> "$STATE/calls"
[ ! -e "$STATE/gh-signed-out" ] || { echo "HTTP 401: made up" >&2; exit 1; }
for a in "$@"; do case $a in (--repo=*) file=$STATE/secrets-$(echo "${a#*=}" | tr / -) ;; esac; done
case "$1 $2 $*" in
("api repos/"*full_name) echo Made-Up/Repository ;;
("api repos/"*) echo 4242 ;;
("secret set "*) printf '%s\t2026-12-23\n' "$3" >> "$file" ;;
("secret delete "*) [ -e "$file" ] || exit 1; grep -v "^$3" "$file" > "$STATE/rest"; mv "$STATE/rest" "$file" ;;
("secret list "*) cat "$file" 2>/dev/null || : ;;
esac
'''
OURS = "made by sign_in.sh for Made-Up/Repository"
POOL, ACCOUNT, ROLE = "pool-edge-llm-bench", "account-edge-llm-bench", "role-edge_llm_bench"      # files of the stand-ins


class SignInTest(unittest.TestCase):
    """SIGN_IN_SH=/bin/dash runs it in another shell. macOS's own /bin/sh is a bash of 2007, which reads some forms otherwise."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="sign-in-")
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name)
        for name, text in (("gcloud", GCLOUD), ("gh", GH), ("sleep", "#!/bin/sh\n")):
            (self.state / name).write_text(text)
            (self.state / name).chmod(0o755)
        (self.state / "services").write_text("devicerun.googleapis.com\niam.googleapis.com\niamcredentials.googleapis.com\nsts.googleapis.com\n")
        for name in ("project", "bucket"):
            (self.state / f"rights-{name}").write_text("serviceAccount:somebody-else@made-up-project.iam.gserviceaccount.com\n")

    def run_it(self, *options, code=0, **more):
        """(what it printed, the calls that change something)"""
        (self.state / "calls").write_text("")
        done = subprocess.run([os.environ.get("SIGN_IN_SH", "sh"), str(SCRIPT), *options], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, timeout=600, env={"PATH": f"{self.state}:{os.environ['PATH']}", "STATE": str(self.state), **NAMES, **more})
        self.assertEqual(done.returncode, code, done.stdout)
        return done.stdout, [c for c in (self.state / "calls").read_text().splitlines() if CHANGES.search(c)]

    def kept(self):
        """What the stand-ins remember."""
        return {p.name: p.read_text() for p in self.state.iterdir() if p.name.startswith(("pool", "account", "role", "rights", "secrets"))}

    def test_without_an_option_it_only_prints(self):
        text, _ = self.run_it()
        self.assertEqual((self.state / "calls").read_text(), "", "not even a question is asked")
        subprocess.run(["sh", "-n"], input=text, text=True, check=True)
        self.assertNotIn("keys create", text)
        self.assertIn("'$REPO/.github/workflows/weekly-phones.yml@refs/heads/main'", text)
        make, undo = text.split("# sign_in.sh --undo runs these.")
        made = re.findall(r"^gcloud (iam \S+(?: providers)?) create(?:-oidc)? (\S+)(.*)", make, re.M)
        for what, name, rest in made:
            self.assertRegex(undo, rf"gcloud {what} delete {name}")
            self.assertEqual('--description="made by sign_in.sh for $REPO"' in rest, not what.endswith("providers"))
        rights = re.findall(r"add-iam-policy-binding (\S+) .*--role=(\S+)", make)
        self.assertEqual({role for _, role in rights},
                         {"projects/made-up-project/roles/edge_llm_bench", "roles/storage.objectUser", "roles/iam.workloadIdentityUser"})
        for where, role in rights[:2]:
            self.assertRegex(undo, rf"remove-iam-policy-binding {where} .*--role={role}")
        self.assertEqual(re.findall(r"gh secret set (\S+)", make), re.findall(r"gh secret delete (\S+)", undo))

    def test_it_does_what_it_printed_and_takes_it_back(self):
        printed, before = [line for line in self.run_it()[0].splitlines() if CHANGES.search(line)], self.kept()
        text, made = self.run_it("--go")
        self.assertIn("can now start phones", text)
        self.assertEqual({(self.state / name).read_text().split("\t")[0].strip() for name in (POOL, ACCOUNT, ROLE)}, {OURS})
        text, taken = self.run_it("--undo")
        self.assertIn("Nothing of it is left. Take weekly-phones.yml out", text)
        plain = [" ".join(line.replace("$NUMBER", "123456789012").replace("$ID", "4242").replace("$REPO", "Made-Up/Repository")
                          .replace('"', "").split()) for line in printed]
        self.assertEqual([c.replace("'", "") for c in made + taken], [c.replace("'", "") for c in plain])
        self.assertIn("Made-Up/Repository/.github/workflows/weekly-phones.yml@refs/heads/main", " ".join(made), "as GitHub writes the name")
        left = self.kept()
        self.assertEqual({name: left[name] for name in before}, before, "the rights of others stay")
        text, made = self.run_it("--go", code=2)
        self.assertIn("identity pool edge-llm-bench (DELETED)", text, "its name is not free yet")
        self.assertEqual(made, [])
        self.run_it("--go", NAME="edge-llm-two")
        self.assertIn("Nothing of it is left.", self.run_it("--undo", NAME="edge-llm-two")[0])

    def test_what_somebody_else_made_stays(self):
        for name, text in ((POOL, "\tACTIVE"), (POOL, "by hand\tDELETED"), (ACCOUNT, ""), (ACCOUNT, OURS + "-two"),
                           (ROLE, "\t"), ("secrets-made-up-repository", "DDP_BUCKET\t2026-01-01")):
            with self.subTest(name=name, text=text):
                (self.state / name).write_text(text + "\n")
                before = self.kept()
                for option, words in (("--go", "Use another NAME"), ("--undo", "nothing was changed")):
                    said, made = self.run_it(option, code=2)
                    self.assertIn(words, said)
                    self.assertNotIn("--undo", said)
                    self.assertEqual((made, self.kept()), ([], before))
                (self.state / name).unlink()

    def test_two_repositories_in_one_project(self):
        self.run_it("--go")
        before, two = self.kept(), {"REPOSITORY": "made-up/two"}
        self.run_it("--go", code=2, **two)
        text, made = self.run_it("--undo", code=2, **two)
        self.assertIn("not all of this was made for made-up/two", text)
        self.assertEqual((made, self.kept()), ([], before), "the sign-in of the first one stays")
        self.assertIn("Nothing of it is left.", self.run_it("--undo")[0])

    def test_what_nobody_can_say_is_not_gone(self):
        signed_out = "the secrets of made-up/repository: cannot be read (HTTP 401: made up)"
        (self.state / "gh-signed-out").touch()
        text, made = self.run_it("--go", code=2)
        self.assertIn("I could not look, so nothing was changed.\n" + signed_out, text)
        self.assertEqual(made, [])
        (self.state / "gh-signed-out").unlink()
        self.run_it("--go")
        (self.state / "gh-signed-out").touch()
        self.assertIn(signed_out, self.run_it("--undo", code=1)[0], "the door is closed, the secrets are not gone")
        (self.state / "gh-signed-out").unlink()
        self.assertIn("Nothing of it is left.", self.run_it("--undo")[0], "a second --undo finishes the first")

    def test_undo_without_a_sign_in_says_that_the_door_is_open(self):
        self.run_it("--go")
        before = self.kept()
        for words in ("ERROR: (gcloud) You do not currently have an active account selected.", "sh: gcloud: not found"):
            (self.state / "gcloud").write_text(f"#!/bin/sh\necho '{words}' >&2\nexit 1\n")
            text, _ = self.run_it("--undo", code=2)
            self.assertIn("I could not look, so nothing was taken back: whoever could sign in still can.", text)
            self.assertIn(f"identity pool edge-llm-bench: cannot be read ({words})", text)
            self.assertNotIn("made nothing", text)
            self.assertEqual(self.kept(), before)

    def test_a_right_that_is_not_taken_back(self):
        self.run_it("--go")
        (self.state / "fails").write_text("*remove-iam-policy-binding*")
        text, _ = self.run_it("--undo", code=1)
        for where in ("made-up-project", "gs://made-up-bucket"):
            self.assertIn(f"a right of edge-llm-bench@made-up-project.iam.gserviceaccount.com in {where}", text)
        (self.state / "fails").write_text("*get-iam-policy*")
        self.assertIn("the rights in made-up-project: cannot be read", self.run_it("--undo", code=1)[0])
        (self.state / "fails").write_text("*describe*")
        self.assertEqual(self.run_it("--undo", code=2)[1], [], "without a look nothing is taken")

    def test_a_service_that_is_off(self):
        (self.state / "services").write_text("iam.googleapis.com\n")
        text, made = self.run_it("--go", code=2)
        self.assertIn("the service devicerun.googleapis.com is off; nothing was changed", text)
        self.assertEqual(made, [])

    def test_stopped_half_way(self):
        for call, code in (("*roles?create*", 2), ("*service-accounts?create*", 0), ("*create-oidc*", 0)):
            with self.subTest(call=call):
                (self.state / "fails").write_text(call)
                text, made = self.run_it("--go", code=1)
                self.assertIn("--undo takes back what was made", text)
                self.assertFalse(any("secret set" in c for c in made))
                self.assertIn("--go made nothing there" if code else "Nothing of it is left.", self.run_it("--undo", code=code)[0])
                for name in (POOL, ROLE):
                    (self.state / name).unlink(missing_ok=True)

    def test_wrong_values(self):
        for name, value in (("PROJECT", ""), ("PROJECT", "x; reboot"), ("PROJECT", "made-up-project\necho x"), ("PROJECT", "Made-Up-Project"),
                            ("BUCKET", "gs://a/b"), ("REPOSITORY", "only-a-name"), ("WORKFLOW", "../x.yml"), ("NAME", "Edge LLM")):
            text, _ = self.run_it("--go", code=2, **{name: value})
            self.assertIn(f"{name}: ", text)
            self.assertEqual((self.state / "calls").read_text(), "")
        self.run_it("--force", code=2)


class WorkflowTest(unittest.TestCase):
    def test_its_parts(self):
        text, caller = WORKFLOW.read_text(), CALLER.read_text()
        self.assertNotIn("artifact", text, "what an artifact holds is public where the repository is")
        secrets = re.findall(r"^      (\w+): \{required: true", text, re.M)
        self.assertEqual(secrets, re.findall(r"gh secret set (\S+)", SCRIPT.read_text()))
        self.assertEqual(re.findall(r"^      (\w+): \$\{\{ secrets\.(\w+) \}\}$", caller, re.M), [(s, s) for s in secrets])
        self.assertIn(f"WORKFLOW:-{CALLER.name}", SCRIPT.read_text(), "the file the sign-in is for")
        self.assertIn(f"/{WORKFLOW.name}@", caller)

    def test_every_workflow_of_the_bench(self):
        """What runs beside the sign-in on the same branch: actions by their commit, and rights that are written down."""
        for path in sorted(WORKFLOW.parent.glob("*.yml")):
            with self.subTest(path=path.name):
                text = path.read_text()
                for action in re.findall(r"uses: (\S+)", text):
                    self.assertRegex(action, r"^\./|@[0-9a-f]{40}$", "an action by its commit, not by a name that can move")
                self.assertRegex(text, r"(?m)^permissions:( \{\}$|\n  contents: read\n\n)", "nothing more for every job")

    def test_its_last_step(self):
        """The exit code of the command is the one of the job, and the summary gets its last line only."""
        script = textwrap.dedent(WORKFLOW.read_text().split("run: |\n")[-1])
        self.assertNotIn("${{", script, "a value of the caller is never part of a program")
        with tempfile.TemporaryDirectory(prefix="workflow-") as folder:
            for name in ("caller", "bench"):
                Path(folder, name).mkdir()
            Path(folder, "bench/bench").write_text('#!/bin/sh\necho "$*"; echo "cloud-week: the last line"; exit 3\n')
            Path(folder, "bench/bench").chmod(0o755)
            done = subprocess.run(["bash", "-e", "-c", script], cwd=f"{folder}/caller", stdout=subprocess.PIPE, text=True, env={
                **os.environ, "SETTINGS": "my file.json", "RUNNER_TEMP": folder, "GITHUB_STEP_SUMMARY": f"{folder}/summary"})
            self.assertEqual((done.returncode, done.stdout.splitlines()[0]), (3, "cloud-week --settings my file.json"))
            self.assertEqual(Path(folder, "summary").read_text(), "cloud-week: the last line\n")


if __name__ == "__main__":
    unittest.main()
