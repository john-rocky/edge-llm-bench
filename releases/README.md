# Release index

`index.json` lists every Android, macOS and iOS benchmark bundle published from this repository, and the ExecuTorch programs for Android, macOS and Linux. Each entry gives the engine versions, archive names, sizes and SHA-256 digests.

`latest` answers "which archive carries this LiteRT-LM version" for each platform and build. From v0.19.0 on, Android has two builds of each version: `standard`, and `pregpu` with Google's prebuilt GPU accelerator, the one to use for the GPU. Prereleases and releases without an archive are left out. Among archives carrying the requested library version, the newest release publication time wins, followed by the newest archive build time and then the release tag that sorts last, with equally ranked archives from the winning release listed together.

```sh
curl -fsSL -o index.json https://raw.githubusercontent.com/john-rocky/edge-llm-bench/main/releases/index.json &&
  jq '.latest["macos-arm64"]["v0.20.2"]' index.json
```

In each entry of `releases`, an archive's `litert_lm_library_version` is the version of the LiteRT-LM library inside it, read from its build record; `null` means the index read no record. For Android, the LiteRT-LM tag and the hashes of the tools and libraries inside each archive are in `android/engine-pins.json`. The library version can differ from the one in the file name: one archive of `macos-yardstick-20261214-3786ea28` is named v0.20.2 and holds the v0.20.1 library, so `latest` does not give it for v0.20.2.

An archive without a recorded library version uses the release's LiteRT-LM version. An archive's optional `built` timestamp comes from its own build record. When it is absent, a date at the start of the archive name or the build date of a single-archive release can supply the time.

An ExecuTorch release (`android-executorch-…`, `macos-executorch-…`, `linux-executorch-…`) is in `releases` only: `latest` answers for LiteRT-LM. Its archive's `files` gives the SHA-256 of each program and of its two licence texts, `NOTICE.txt` and `THIRD_PARTY_LICENSES.txt`.

An archive has `coreai_models_commit` when its own `BUNDLE.json` pins Core AI. The release's `engines.coreai-models.commit` is present only when every archive has that same pin.

`./bench pin-watch` reads the public index and reports the newest stable version with all
weekly variants on each platform. Android needs both `standard` and `pregpu`. The Mac and
iPhone each need `standard`. A pin move requires one version newer than every platform pin.
For a local snapshot, run `./bench pin-watch --index releases/index.json`. Add `--json` for
JSON output. Exit codes are `0` when there is no common upgrade, `10` when there is one, and
`2` for a usage or input error. The command prints the new pin values and archive SHA-256
digests; `scripts/pin_bump.py` writes the whole move.

`source` says where an entry's engine versions come from: `manifest` (the release's own `release.json`), `bundle-records` (the build records inside the bundle, copied to `records/TAG/ARCHIVE/`; a LiteRT-LM version in the tag or archive names stays) or `derived` (the tag and archive names; `null` where they do not say).

## Release the ExecuTorch programs

[ExecuTorch programs](../.github/workflows/runner-releases.yml) builds and checks
packages on `main`. All jobs need the repository variable `BUILD_RUNNERS=yes`,
even on manual runs. That switch enables release checks, builds, artifact
uploads and the daily verdict. `PUBLISH_RUNNERS=yes` alone starts no jobs.
Set both to `yes` to publish successful builds automatically. Either switch
accepts any case of `yes`.
Only the four publishing jobs can write to the repository. Each runs on a
separate machine and never starts any of the downloaded programs.

At 02:23, 10:23 and 18:23 UTC, `look` checks stable ExecuTorch releases from the
last 60 days. GitHub often starts these runs hours late, so another clock can ask for
the same with `gh api repos/OWNER/REPO/dispatches -f event_type=look`. It skips published platforms. For Linux it starts at v1.7.0.
A manual run can also add Linux to an older release. With `PUBLISH_RUNNERS` unset, a
checked package waits for publication. The summary gives the `gh run download`
command while the artifact is available. Losing a day-old artifact does not
restart the wait. Turning on publishing orders a fresh build even if earlier
builds succeeded. After a publication attempt, `look` orders another build once
the artifact is an hour old, and the last one at 16 hours. It goes by the highest run ID and attempt with a
successful build whose artifact is still there. A missing artifact can be
rebuilt sooner.

Two failed builds or two unsuccessful retries after a publication attempt pause
that platform for the tag. Each scheduled `look` records the earlier build run IDs
in a step name. If it cannot read that step next time, it uses the newest runs.
Either way it reads at most twelve job lists. At 02:23 the workflow fails for a
pause or a successful build still unpublished after a day.

Scheduled runs build at most one MLX and one Linux version at a time, starting with the oldest
one ready to build. They skip versions that are waiting or paused, but no later Linux version is built while the first package waits. To build all
missing packages for a particular version, even during a wait or pause or after
the 60 days, start a new run on `main` with its upstream tag, for example `v1.7.0`.
If an upstream tag cannot be read, `look` reports it and goes on with the others.

Linux x86-64 uses XNNPACK on the CPU. The release `linux-executorch-TAG` has
`executorch-TAG-linux-x64-xnnpack.tar.gz` and its SHA-256 file. It holds
`llama_main` and `et_llama_passes`. The release notes give the minimum glibc
version for the pair. Each program's `minimum_glibc` in `BUILD_INFO.json` comes
from its highest required GLIBC symbol version. The build stops above 2.39.
The programs link libstdc++ and libgcc statically.

The three arm64 packages are Android and macOS with XNNPACK for the CPU,
and macOS with MLX for the GPU under the tag `macos-executorch-TAG-mlx`.
Both arm64 XNNPACK packages hold `llama_main` and `gemma4_e2e_runner`. Android
also holds `et_native_bench` and has a separate archive of function names.
The MLX package holds `llama_main`, `et_llama_passes` and `mlx.metallib`, which
has to stay beside them. It runs on macOS 14.0 and later.
The arm64 XNNPACK builds add [et_llama_passes](../android/executorch/et_llama_passes.cpp)
for Qwen 3 and [et_gemma4_passes](../android/executorch/et_gemma4_passes.cpp)
for Gemma 4. They run the prompt several times in one process with the same
libraries and options as the program beside them. See `--passes` and `--rest`
in [passes.h](../android/executorch/passes.h).

On Linux and the Mac, `llama_main` generates text from a short prompt with Qwen3-0.6B.
For the same prompt with `--passes 2`, the job checks that `et_llama_passes`
generated two readable texts within the requested 128-token limit per pass.
The MLX job does the same with an MLX export of that model.
Both Gemma programs run with `--help` only. Android jobs check
imports against the API 23 NDK stubs. No phone runs these programs in this job.

Each version and platform can publish independently. If a build leaves no
checked package, its publisher reports that in the summary and finishes
successfully on the first attempt. On a rerun, a missing package fails it.
A package that was checked and stored can publish even if a later step of its
build failed.
Every pass program must be present for automatic publication. If one is missing
from an arm64 XNNPACK package, the summary and `release.md` name it and scheduled
benchmarks that need it wait. Linux and MLX builds stop if a pass program is missing. Check `BUILD_INFO.json`
and `SHA256SUMS` for the exact set of programs.

The local checker reports the sizes and SHA-256 hashes of the files it checked,
including the notes and source licences. The build verifies those bytes, runs
the platform checks and adds the results to the notes. It writes `checks.json`
last. This file records the run, attempt, package label, both source commits and
the names, sizes and hashes of the final files. It stays in the Actions artifact
along with the source licence list. The publisher checks the artifact digest,
the record and the files, including licences, local paths and possible keys.
It takes packages only from this run and attempt. Rerunning just the publisher
cannot reuse an earlier build.

Each publisher creates a fresh draft and uploads only the archives and their
checksum files. It checks the uploads on GitHub and leaves the latest release
unchanged. If the reply to draft creation is lost, it waits briefly for the
draft marked with this run and attempt. If it cannot confirm the draft, it
stops. The next eligible run starts over. Old drafts stay private. The summary
lists their IDs so you can delete them after checking that their runs stopped.

An existing tag or published release stops publication. The publisher checks
both again just before publishing. If two drafts race at that point, only one
can create the tag. Each publisher checks the public release ID and files on
GitHub before reporting success. The loser leaves its draft alone. If somebody
makes the tag by hand at that moment, GitHub publishes the release at that tag.
If the tag is not at the commit that the publisher asked for, it fails and asks you to
check the release, which is already public.

The tag is at the commit of the run. If the workflow files of `main` changed during the
build, GitHub refuses that commit, and the tag is at the newest commit of `main`. The
release text names the source that was built in either case.

For a local build, sign in with `gh` and run from the root of a clean checkout.
Use an empty or missing directory outside the checkout. For Linux x86-64 use
Ubuntu 24.04 with GCC, G++, Make, binutils and Python 3.12 with venv.

```sh
python3 scripts/executorch/release_runners.py v1.7.0 --target linux --root "$HOME/et-linux-v1.7.0"
```

Android is the default on Linux. For Android install the NDK r28c (`28.2.13676358`) under `$HOME/Android/Sdk/ndk`.

```sh
python3 scripts/executorch/release_runners.py v1.7.0 --root "$HOME/et-android-v1.7.0" \
  --ndk "$HOME/Android/Sdk/ndk/28.2.13676358"
```

On an Apple silicon Mac, select Xcode 27 and check it with `xcodebuild -version`.

```sh
MACOSX_DEPLOYMENT_TARGET=27.0 python3 scripts/executorch/release_runners.py v1.7.0 --root "$HOME/et-mac-v1.7.0"
python3 scripts/executorch/release_runners.py v1.7.0 --root "$HOME/et-mac-mlx-v1.7.0" --backend mlx
```

Keep the directory for this build alone. Repeat the command to resume a marked
directory. The command prints where it kept any replaced files. If the destination
tag or release exists, it stops. Otherwise review `release.md` and the files, then
paste the printed `gh release create` command to make a draft. Check the draft
on GitHub before you publish it. The local command runs independently of both switches.

## Checked llama.cpp releases

`upstream` in `index.json` names the newest llama.cpp release this repository has checked, by its build tag, and
`upstream_releases` says what was checked of that one and of those before it. The files stay on llama.cpp's own release
page: `https://github.com/ggml-org/llama.cpp/releases/download/BUILD/NAME`.

```sh
curl -fsSL https://raw.githubusercontent.com/john-rocky/edge-llm-bench/main/releases/index.json |
  jq '.upstream["llama.cpp"] as $build | .upstream_releases["llama.cpp"][$build]'
```

`release` is the named release the build belongs to (llama.cpp tags several builds a day; `vX.Y.Z` is the one it names)
or `null`, `published` its day, `checked` the day it was checked here. `archives` has one archive for each platform (`android-arm64`,
`linux-x64`, `macos-arm64`, `windows-x64`; the plain CPU one on Linux and Windows) with its size and SHA-256, and
`android-arm64-snapdragon`, the one for a Snapdragon phone's GPU and NPU, when the build has it.
`"checked": "hash"` means that it was downloaded here and its SHA-256 taken from those bytes. `"checked": "ran"` means
that its programs also ran in this benchmark: `ran_on` names each device and the day of its first run, read from the
records under `results/`, whose engine files had the registered SHA-256 on the device itself. An entry is never changed
later; a device can be added to it.

```sh
./bench release-watch --json /tmp/upstream.json
python3 scripts/upstream_index.py add --from /tmp/upstream.json     # exit 10: added, 0: nothing new, 2: nothing written
python3 scripts/upstream_index.py check
```

## Prepare a weekly LiteRT-LM pin move

Run the command from the root of a separate checkout.

```sh
python3 scripts/pin_bump.py v0.21.0 --date 2026-12-19 --from v0.19.0 --dry-run
```

Remove `--dry-run` to apply it. The command reads the public index by default.
`--index PATH` selects a local copy of the index. `--from TAG` checks the
expected old pin against the lock, Android registry, and Apple bootstrap.

The command verifies the two Android archives, updates the pin files and matching
Android LiteRT-LM rows in `matrices/*.cells`, and runs the matrix and anchor
checks. The Windows PC and the Linux machine move in the same change: the command
sets `windows_pins` in `windows/engine-pins.json`, and Linux follows the pin. It moves
nothing while one of the two has no entry of the new release (`windows/engine-pins.json`,
`ops/linux-engines.json`) or no run of it in `results/summary/device-runs.csv`, and names
what is missing. One run is enough: a backend of the two without one is named and holds nothing. The way back is the reverse of that one commit: the tables follow the pin of
their checkout, so a release that the pin left again stands only in the lines beside the pin. `pin-bump-report.md` lists the command, row, patch, and device-output
reviews needed before rollout.

## Version trigger

Prepare a review request when a runtime has a newer release. The trigger reads
the checkout, creates patches in a scratch clone, and runs the data pipeline
checks on the changed trees. It leaves the checkout and devices untouched.
The checks run in two waves: first the steps that took less than 30 seconds in the
last request, then the others. A change that is red in the first wave does not begin
the second; the request names everything that was red in it. A step without a length,
as in the first request of all, counts as a long one.

```sh
./bench release-watch --json /tmp/upstream.json
./bench version-trigger scan --index releases/index.json --upstream /tmp/upstream.json
./bench version-trigger run --index releases/index.json --upstream /tmp/upstream.json --out /tmp/version-requests
./bench version-trigger checks /path/to/checkout
./bench version-trigger approve /tmp/version-requests/litert-lm-v0.21.0 --by NAME
./bench version-trigger apply /tmp/version-requests/litert-lm-v0.21.0 --checkout DIR --part beside
./bench version-trigger apply /tmp/version-requests/litert-lm-v0.21.0 --checkout DIR --part move
```

`checks` runs every workflow step and lists failures at the end. Use `--jobs 6`
to run up to six steps at a time. Each step has its own temporary home and
scratch space. Steps that share runner files or install packages for their job
run in order. With `--against /path/to/base`, a failed step runs again alone,
then on the base checkout if it still fails. The command exits 1 only when a
step is red here only.

`--upstream` supplies optional version tags for llama.cpp, ExecuTorch, MLX Swift
and MLX Swift LM. `./bench release-watch --json FILE` writes that file from
GitHub (it needs `gh`), PyPI and Maven: each runtime's newest named release, also
of the runtimes that the trigger does not read, and for llama.cpp
the build `b<number>` on the commit of its named release `vX.Y.Z`, once that
build's page has its archives. A runtime whose server did not answer is missing
in the file and named under `not_read`, never kept from an earlier run; the
command then exits `1`. `--no-download` runs the pin writer in dry-run mode and
fetches no llama.cpp archive.

Use `run --on mac` for the Mac alone or `run --mac-pairs` to include its pairs in a request for all platforms.
Without either, a request leaves these pairs out and says why. For MLX Swift and for a llama.cpp that no published
Mac program holds, a local run can read the program in this checkout's `.build/beside/`. The release road sends its
entry to the computer that prepares the patch. The entry and lines go into the same commit.

Exit codes are `10` for a new candidate or prepared request, `0` for no work or
success, `1` for failed standalone checks, and `2` for errors or refusals.
`run` exits `11` when it found a newer release that has nothing to ask a person
for: no line can run it beside the pin and there is no pin to move. No request
is written then; one line, `nothing to run: ...`, counts the lines by the reason
that keeps them out. A release whose builds could not be downloaded or checked
gets no request either: one line, `failed: ...`, says why, the exit code is `2`,
the other releases' requests are written, and the next run tries again.
A llama.cpp build whose SHA-256 the `--upstream` file does not name is not
entered: that is such a failure too. When only the move of the LiteRT-LM pin
cannot be made, the request is written with the lines beside alone, and
`SUMMARY.md` says why. No later run completes it: delete its folder and run the
trigger again. A run that is told to end removes its
folders and says so in one `failed:` line; what a killed run left, the next one
removes. A download ends with the run that started it.
Each request contains `REQUEST.json`, `SUMMARY.md`, available `beside.patch` and
`move.patch` files, the release `index.json`, pin-bump log and report, and check
logs as applicable. Applying either part requires a person's word in `WORD.json`.
Commits that touch only `results/` may come between the request and its patch; after
any other commit `apply` refuses and the request is prepared again. It also refuses,
with exit code `3`, a part that turns a check red or whose checks did not all finish.
Review and commit the staged beside change before applying the move at rollout.
The two go on in this order, or the move alone: it then brings the beside
change with it, and the files end the same. `--part move` waits until the Windows PC
and the Linux machine have measured the release beside the pinned one, as far as their
lists run it, and says which of them has not.

A LiteRT-LM release is measured on each platform as soon as that platform has all
its bundles (Android needs `standard` and `pregpu`), whether or not the others
have theirs. `REQUEST.json` then names the platforms that have it under `out_on`,
its lines are for those alone, and it has no `move.patch`: the pin moves only to a
release that every platform has, as `./bench pin-watch` reports it. When more
platforms have the release, the next `run` prepares another round in a folder of
its own, `litert-lm-v0.21.0-round2`, from what the checkout holds by then: lines
that are already there are counted and not added again, the lines of the platforms
that came later are added, and once every platform has the release `move.patch` is
there too. The files end the same as with one round, as long as the phones' times
stay the same. When some platforms have a newer release than all have, both are
prepared; `--release TAG` asks for one.

For LiteRT-LM, `beside.patch` holds the lines that run the new release beside
the pinned one on the phones, and the release's two Android builds in
`android/engine-pins.json`, entered by `scripts/pin_bump.py --beside`. Nothing
has to be put on a phone by hand: the evening step of the weekly job sends the
builds, and each following night runs a list's pinned line and the line beside
it one after the other. `SUMMARY.md` gives, for each phone, how many such lines
it runs, the time they add to each list, the nights its week then takes, and
the lines left out because a night or the week does not hold them. On the Mac
the lines of the weekly table and of the 1,024 / 256 list get their pair when `releases/index.json` names a
published Mac program with the release ([docs/dashboard-cells-v1.md](../docs/dashboard-cells-v1.md),
"Two Mac programs in one session"); until then the request says so, and a run
after that release adds them. The time
comes from the phone's job logs in the checkout (`logs/dashboard-job/`); on a
computer without them `--lengths` reads the output of
`scripts/hold_eta.py history <phone> --json` for each phone. `move.patch` takes
the lines out again.

For llama.cpp, `run` downloads the release's own Android archive with
`android/scripts/fetch_llama_android.sh`, compares its SHA-256 with the one
GitHub states (from the `--upstream` file), and enters the build in
`android/engine-pins.json`; the phones then get it and its lines the same way.
When a phone's weekly list has a llama.cpp line on the GPU
(`backend=gpu engine-build=<build>-snapdragon`) for a model that the phone's
`gpu_lines` in `ops/dashboard-v1/schedule.json` names, the release's
Snapdragon archive is entered too, as `<new build>-snapdragon`, and that line
gets one beside it with that build, in whichever list it stands. A release without
that archive brings the CPU lines alone.
Its pin still moves by hand. For both runtimes the registry only grows: the
entries that were there and `android_pins` are read back and must be unchanged,
else there is no request.

## The release road

`scripts/release_road.py tick` walks each new release of LiteRT-LM, llama.cpp, ExecuTorch and MLX as far as it can go
without a person, then ends. It can be started at any time and twice. Its state is one small file per release,
`logs/releases/RELEASE/STATE.json`, where RELEASE is for example `litert-lm-v0.21.0`.

```sh
./bench release-road tick [--dry-run]
./bench release-road status
./bench release-road drop RELEASE --why "what is wrong with it" [--platform android]
./bench release-road retry RELEASE
./bench release-road take llama.cpp-b13642
```

1. It reads the release index and the pins on origin/main, the newest named releases of ExecuTorch and MLX, and llama.cpp's
   releases. A runtime gets one new version a week: while one is beside the pin for less than seven days, a newer one waits.
   Of llama.cpp that is its newest named release or, when it has named none for seven days, its newest build that is a day
   old and has its files; several come out a day. `take` names the build that comes next, and that one does not wait.
   A new LiteRT-LM release brings llama.cpp's newest build along within a day, once: it does not wait, a
   named release does not wait for it, and the next newest build does.
   A version that was taken out leaves its week to one more, which may land the same day; when that one is taken out too,
   the next waits until the week is over. After a `drop`, `beside_auto` off is what keeps the next one away.
2. It prepares the request with `scripts/version_trigger.py`, on `road_host` or, without it, `page_host` where `ops/local-paths.json` names one.
3. It puts the lines beside the pin onto main, in one commit, when a person approved the request or the switch
   `beside_auto` is on in this checkout's own `ops/autopilot/switch.local.json`. The switch covers less than a person
   can: every check of the workflow ran and passed (one that is red by chance, with the lines or without them, counts for
   nothing; one that needs a Mac may be red on another computer, with the lines and without, when `needs-a-mac` in
   `.github/release-checks.tsv` has it, and is named; so may one that needs PowerShell where there is none, `needs-powershell`),
   and the change adds lines with `beside=` and that release's own builds, nothing else. No pinned line, pin,
   build of another release or ranking changes. A pin moves only by a person's word. The switch is `true`, or a list of
   names: `["android"]`, `["android:pixel8a", "windows"]`; the platforms are android, iphone, mac, windows and linux, and a
   phone is its key in `ops/dashboard-v1/schedule.json`. A phone that is not named stands in the `exclude-on=` of each new
   line. A longer list counts from the next version on, or for this one after `drop` and `retry`. A name that is not known
   lands nothing, and the line in the ledger says so. ExecuTorch on the Mac still needs its runners staged
   before the push and a person's word. The other Mac programs need no such step.
   A check that is red on main itself does not keep the lines off when it shows the same cases with them, or fewer, and
   named all that is red in it both times: `SUMMARY.md` has it with its cases, and the morning check says once that main
   is red. One that shows another case with the lines, or that broke off before its end, does. So does one that the
   nights rely on (`always-holds` in the same file: the lists, the plan of a night, the time limits, the post) or that reads
   the weekly lists.
   The test of the weekly job takes longest: it runs as one check for each group of cases that it names (`IN_GROUPS` in
   `scripts/version_trigger.py`). A check that used more than 70 % of the time a check may take is named once in the morning
   check, with its numbers, and holds nothing.
4. Main moves all day. Commits that touch only `results/` change nothing. After any other commit the patch is made again:
   the same bytes keep their word and are checked again there, other bytes are a new request. A check that took five minutes
   or more and passed with these lines does not run again there. GitHub runs all of them on the commit that lands.
   The checkout the nights use follows a landing, unless the weekly job would not start with what is on main then.
   Lines land until 20:25 for the coming night. The evening step reads the lists once, at 20:30 (`evening_send` in
   `ops/dashboard-v1/schedule.json`), and sends the builds they name; a night reads them again and leaves out a whole
   list that names a build the phone does not have. So from 20:25 until a quarter of an hour after the night's last
   phone firing nothing lands. The line says from when on, and which night is the first.
   A night runs from noon to noon, however many lists ran in it.
5. It takes the lines out again when the new version gave no record on any phone in its first two nights, or when its
   build kept a phone's list from running on two nights. A computer's lines go, and the other places keep theirs, when the
   version gave no good run on the first two days there and `results/summary/beside-failures.csv` says that it failed.
   One model that fails on two days while others run keeps its line, and the morning check says so once. Before that it reads GitHub's own run of its commit. A step of a
   job that runs on a Mac, or one that could not run where the checks ran or ran there on an earlier commit alone, green on the commit before and red here, runs once more there; when it is red again the lines
   go out. For whatever else is red they stay, and a person is told once, with the address of the run. A job that met its
   time limit is no answer: the lines stay, and the evening says so. One that was cancelled, or that GitHub had no machine
   for, is none either: the run of a later commit counts then, which has the lines too. Without one GitHub is asked to run
   that job again, three times at most and ten minutes apart; then the morning sheet says once that it has not run yet.
   `drop` takes lines out by hand;
   the words of its `--why` stand in the commit message on main. The lists are then the old bytes again. Builds that the
   landing entered go too, unless a record names them.
6. `NUMBERS.md` in the request compares the two versions per device and model, by the rule of `scripts/changed.py`; a
   computer's round has its own. The morning check says it twice for each round, when the first pairs are measured and
   when all are: how many numbers are faster and slower on each device, and which are slower.
   When every phone has its pairs, the word about the pin is asked. A number that is slower on one night only is
   measured on one more night first.
   A phone's week does not always have the time for every line of a new version. The lines of its first table on the page
   come first, then the others in the order of its lists. What had no time stands in `logs/releases/WANTED.tsv`, both rows
   word for word, for seven days from its first night, for runs in a phone's free hours
   (`release_road.wanted(checkout, phone, day)`). Another program writes its pairs into a file of its own beside it,
   `WANTED-<name>.tsv` in the same form.
   A phone without room for what the new lines write runs its lists without them, which says nothing about the version.
   After three such nights in a row the morning check says so once, with how much room is missing.
   When the pin's move could not be written yet, because a program of the version is not on record, the road says so and
   asks for the move alone whenever main has changed, until it is there.
   The pin moves for every device in one commit. So the word about it is not asked while a computer has no program of the
   version or has never run it: the line names what is missing, and after seven days a person is told.
7. The last step is the comparison on the page. Until a build of the page holds it, the line says which link is missing;
   the morning check says once when it is there.

A LiteRT-LM release that only some platforms have starts for those at once. When more platforms have it, the same
release gets a second state, `logs/releases/RELEASE-round2`, with its own request, checks, word and landing: the lines
of the platforms that came later, and the patch that moves the pin once every platform has the release. The first
round's lines are followed and compared meanwhile; the word about the pin is asked only when every platform has it.
`beside_auto` off means that nothing lands without a word: the tick still prepares, checks and writes its ledger line. To stop
that too, unload its timer. A `drop` typed while a tick works is done by that tick before it ends.

When a newer version comes, the older one's lines stay until the newer one's go onto main, and leave in that same commit, on
each platform that gets newer ones. While the newer one waits for its checks, a word or the morning, the nights of the older
one go on.

Lines that a person put onto main are followed like the road's own, and are never taken out by themselves: the ledger line
says so when they should go, with the command. The next tick books them without running the checks, and names the commit that
brought them; what they are is computed on main as it is, without them. A new version never waits for them: it is taken first, and they have no week of their own. Such a release is
complete as it stands, also when only a part of its lines was put there: nothing is added to it.

With `"push_bench": true` and `"beside_auto": ["mac"]` (or `true`), the Mac gets its own request as soon as its
program is ready. Other platforms go ahead meanwhile. For LiteRT-LM the road looks in `releases/index.json` for
a published Mac program with that version. A published program works for llama.cpp too. For other llama.cpp
releases and for MLX Swift, set `release_programs` in the measuring checkout and run on that Mac

```sh
python3 scripts/build_mac_beside.py VERSION --record
```

This needs the pinned program built by `scripts/build_yardstick_mac.sh`. The command reuses a matching second
program or builds one and writes `mac-<runtime>-<version>.json`. Keep the program in that checkout. Only its entry
travels to the checks host. MLX Swift starts with this Mac request. A missing or unusable record waits for another tick.
If you run your own page, it must keep captures named `..._beside<tag>` out of the pinned release's cells and history.

After rebuilding the pinned program, run the command again for each release still in use. It builds the matching
second program and renews the record. For lines already on main, run the same command with `--register` as well
and review and commit the replacement in `ops/beside-pins.json`. The switch only adds entries.

The iPhone needs a second signed app for each release. Its rows take no `beside=`. On the measuring Mac run
`python3 scripts/build_ios_apps.py due` daily after fetching main, outside the Mac's measurement hours
([setup and signing](../docs/dashboard-cells-v1.md#two-apps-on-the-iphone)). The iPhone's morning job runs the
short list for that engine. Once a pair reaches main the phone has a table in `NUMBERS.md`. Until then the word
about the pin names the missing run only where the schedule asks for pairs and the shelf names a numbered weekly app.

The Windows PC gets a round of its own when the switch names it and the release's program is on record in
`windows/engine-pins.json`. A program that comes days later brings its lines then; nothing waits for it. The Linux machine gets
one the same way, with its programs in `ops/linux-engines.json`.

How soon, with the extra sessions switched on and room in the schedule: Android phones and the Mac measure a new
release on the next free night and what moved on the night after, the Windows PC and Linux on their next free
mornings, and the iPhone after its list of the morning, as soon as its second app is built.

`drop RELEASE` takes the lines of all rounds out, with `--platform mac` those of one platform alone.
When it could not push (`push_bench` off, hours without a push) it says `NOT taken out` and ends with 1: type it again.
A round that has nothing to run is prepared again only after main changed outside `results/`.

While another prepared pin move waits (`pending_moves` below), lines go onto main, or out of it, only when it is
proved that the waiting patch applies after that as it does before, and that the two together change nothing more.

Every start writes one line into `logs/dashboard-job/ledger.tsv` (device `release-road`). A push is named there with its
lines, its checks and the command that takes it out. A step that fails is tried again at the next two starts, then it
waits for a person and is said once. `release_road.news(checkout, since)` gives the pushes and what waits for a person.

Keys of the untracked `ops/local-paths.json`, all optional:

| Key | What it names |
|---|---|
| `release_programs` | folder of program records read by the road, also where the measuring Mac writes them with `--record` |
| `road_host`, `road_host_dir`, `road_host_quiet` | the main host and folder for the road alone, with an optional quiet file. These replace all three page keys together and leave page builds alone |
| `page_host`, `page_host_dir` | the main host and folder for preparations and checks by ssh without the road keys. Without either pair the road runs here |
| `page_host_quiet` | a file there: while it exists nothing starts. While the checks run it holds a line of theirs, which goes at their end |
| `quiet_hours` | a file there with the hours in which something is measured, a line `START END words` each, in seconds since 1970: the checks begin only when none of them meets their own time. They add a line of their own that begins with `#`, for people only |
| `quiet_mark` | a file there that exists while something is measured. For either of the two the checks end at once, a minute and a half before a booked hour at the latest, and begin again when they can |
| `checks_host` | a computer that is asked for the checks before the main host, with the same folders and files. It gets a clone of this repository and the lengths of the phones' runs, nothing else. When the checks had to end there for a measurement, they begin again on the main host |
| `checks_free_gb`, `checks_disk_gb` | so much memory, and so much room on the disk of that folder, has to be free before the checks begin; without them nobody looks |
| `checks_host_minutes`, `checks_minutes` | how long the checks take on `checks_host` (60 without it) and on the main host (240) |
| `checks_at_once` | how many steps of the checks run side by side there, a number from 1 to 64; without it one after the other |
| `mac_timing_lock` | a file here: while it holds a line, git and the reading of numbers wait |
| `pending_moves` | a folder of prepared pin moves: `NAME.ready` with the lines `patch FILE` and, when it has a day, `monday YYYY-MM-DD` (or a JSON object of the two), and `NAME.landed` or `NAME.restored` once it is on main or taken back |
| `no_push` | hours in which nothing is pushed, `["Sunday 10:00-12:00", ["2026-12-31 09:00", "2026-12-31 12:00"]]`: every week, or once; in this machine's time |
| `version_exporter` | a program of your own that writes further version comparisons for the page (switch `export_versions`) |

`ops/dashboard-v1/com.edge-llm-bench.release-road.plist.template` starts it every half hour. A start with nothing to do
takes some seconds.

## Update it after a release

From the repository root, with `gh` signed in. Only releases whose tag starts with `android-litert-lm`, `android-executorch`, `linux-executorch`, `macos-yardstick`, `macos-executorch` or `ios-yardstick` are indexed.

A new macOS or iOS release needs a `release.json` among its files (`scripts/release_manifest.py make`), or its build records copied to `releases/records/TAG/ARCHIVE/` (ARCHIVE without `.tar.gz`). Without either, the update stops. For every ExecuTorch release, including Linux, copy `BUILD_INFO.json` and `SHA256SUMS` from its archive into that records directory.

```sh
(
set -eo pipefail
work="$(mktemp -d)"
gh api --paginate 'repos/john-rocky/edge-llm-bench/releases?per_page=100' |
  jq -s 'add | [.[] | select(.draft | not) | select(.tag_name | test("^(android-litert-lm|android-executorch|linux-executorch|macos-yardstick|macos-executorch|ios-yardstick)"))]' > "$work/releases.json"
jq -r '.[] | select(any(.assets[]; .name == "release.json")) | .tag_name' "$work/releases.json" |
  while read -r tag; do gh release download "$tag" --repo john-rocky/edge-llm-bench --pattern release.json --dir "$work/manifests/$tag"; done
python3 scripts/release_manifest.py index --releases "$work/releases.json" --manifests "$work/manifests" --records releases/records --out releases/index.json
python3 scripts/release_manifest.py check --releases "$work/releases.json" --index releases/index.json
)
```

To see what changed on GitHub since the last update, run the block without its `index` line: `check` then prints each release, file name, size or digest that differs, and exits 1.

## License notices

The `LICENSES-*.txt` files of these releases leave out the notices in four of MLX core's own source files (MLX core commit `ce45c525`): `macos-yardstick-20261203-b7de010a`, `macos-yardstick-20261204-3b4571c8`, `ios-yardstick-20261204-3b4571c8`, `macos-yardstick-20261210-5eab7c46`, `ios-yardstick-20261210-5eab7c46`, `macos-yardstick-20261214-3786ea28`, `macos-yardstick-20261218-af48c4ca` and `ios-yardstick-20261218-af48c4ca`. Those notices are in [`notices/mlx-core-ce45c525.txt`](notices/mlx-core-ce45c525.txt). Later releases carry them in their own `LICENSES-*.txt`.

## MLX Swift programs for Macs without Xcode

[MLX Swift programs](../.github/workflows/mlx-swift-programs.yml) looks at 03:53 and
15:53 UTC for the two newest settled releases of MLX Swift. When the release
`mlx-swift-programs` has no program for one of them and today's
`next/programs/mlx_swift`, a Mac of GitHub builds it in about ten minutes.
It uses the switches of the ExecuTorch programs: `BUILD_RUNNERS=yes` lets it
build and keep the files for seven days, and `PUBLISH_RUNNERS=yes` as well adds
them to the release. Only the publishing job can write to the repository. It runs
on another machine, reads the archive without starting anything in it, and adds
a `.licences.txt` first: the licences and notices of every source, each with its
commit. Files of the release are never replaced. A change to
`next/programs/mlx_swift` gives the next program another name.

`next/releases.py` takes a program from there on a Mac without Xcode when its
release, macOS version and sources fit, and GitHub's SHA-256, the download and
the archive agree. To build one by hand, start the workflow with a `tag`.
