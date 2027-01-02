# One table from every record

This folder turns the speed records of the bench into one page. A row is one model on one processor,
with one task and one condition. The runtimes stand side by side in it. You need Git and Python 3.9 or newer, about 1.5 GB of disk space, and nothing else: no model, no phone, no `setup`. On Windows, use PowerShell and type `py -3` or `python` for `python3`, in printed commands too.

```sh
git clone --depth 1 -c core.longpaths=true https://github.com/john-rocky/edge-llm-bench
cd edge-llm-bench
python3 next/make.py --records results/raw --out mine/page
```

Do you have the clone of the front page already? Do not clone again. It has no raw records, and the command says `results/raw is not a directory`. Type these two lines there first, then the last line above:

```sh
git config core.longpaths true
git sparse-checkout disable
```

Then open `mine/page/index.html` in a browser. Run all commands of this guide in the top folder of the clone.

The second line downloads the records (about 1 GB on disk) and prints nothing while it works. To put your runs beside the published numbers, give both folders in one command.

```sh
python3 next/make.py --records results/raw --records mine/results --out mine/page
```

The command reports
each stage and prints the page path when it finishes. All public records took four minutes to read on a desktop PC (Ryzen 7 5800X) and 13 on a Windows laptop (Core Ultra 9 386H). Where Node is
installed, the page is then drawn and checked in every state, which can take another hour. For a first look, give one folder of `results/raw`, for example `--records results/raw/2026-12-25-windows-package-turns-q06`: that takes seconds.

Keep the folders outside one another and separate from `--out`.
The order in which you type them changes no number. The records of this checkout’s `results/raw`
keep their paths, and every other path starts with the folder as typed, so `./mine/results/` adds
`mine/results/`. If you give only parts of `results/raw`, the part whose name comes first keeps its paths. Without any of them it is the folder whose name comes first
(uppercase letters sort before lowercase ones). A home such as `/home/you` or `/Users/you` is written as `~`. If two folders
produce the same name for a folder, file, set or launch, the command lists both folders and stops.

Copies count once. The original is the record of `results/raw`, or else the one in the folder whose
name comes first. Only the records of `results/raw` get web links.
The output includes `folders.json` with the arguments in order.
Use `--made-at 2026-12-30T09:00:00+09:00` to set the build time. Runs starting more than 24 hours later are left out. In older records, a start without an offset is read as UTC. It must exceed that limit even at UTC+14.


To measure a model of your own and see it in the table, read [ADDING.md](ADDING.md).

## How to read the table

- **A row holds one condition.** A 4-bit file, an 8-bit file, a run with a draft model and the first reply
  after a start each have a row of their own. A file that mixes widths belongs to the smallest width that
  holds at least a tenth of its weights. Widths up to 4 bits count as 4, those from 5 to 8 as 8. **Details** shows the mix.
- **Newest** shows the newest release of each runtime that was measured on the line; where a newer one is left out, **Details** says why.
  It shows the last complete measurement of each model file with that release, even if an earlier one was faster. If other programs ran beside it or just before it, **Details** says so.
  A later one does not take its place if it did less of its planned runs, has other settings, or has a warning such as “clock ceiling fell”, which **Details** names.
  Of two files, it shows the one whose reply comes first.
  **Fastest decode** shows, for each runtime, the set of runs with the highest Decode speed, among its complete sets whose answers were counted and
  did not fail the check and, unless their answers failed the check, the set that Newest shows and the earlier ones by another program whose place it took.
  Of repeats by one program only one takes part, usually the newest, so **Details** can hold a faster one.
  A speed with too few runs or passes, or marked as wrong, comes last. Apart from these sets, one with a warning takes part only where nothing better placed does. Where no release has a complete set, one with too few runs stands and says so. **Same day** shows the newest day
  on which at least two runtimes ran on one device. A run that was planned with one runtime alone counts towards the two only where no day in the 35
  days up to it has two runtimes without such runs. There a speed timed in an older way counts only if the same file and program has none timed as now,
  or if Newest shows such a speed of that runtime too. Otherwise only what that way did not change is shown, such as the prompt speed.
- **Total time** starts when the program asks the runtime for a reply and ends when the call returns. If no clock says when it returned, we add
  the engine’s own times for that pass up to the last token. Where our program stopped its clock and the engine wrote on, no whole time is shown,
  and the table says why.
- **The page shows numbers and the conditions of each one.** It does not say which runtime is better. **Colour the fastest** is off when the page opens, unless the link has it on. It marks
  in green, in the Decode columns alone, the highest number of a row and those within 5% of it before rounding. In **Same day**, a chosen
  runtime without a Decode speed for that day still counts with the one in **Newest**, but only in the search for the highest, and gets no green itself. Where a letter in **Newest** says
  that a runtime decoded faster in another set of runs, the other runtimes are green only within 5% of that speed too. For the 5% it looks at the numbers only: they can be from different
  days, files or releases. The answers of a file are checked apart from the speed runs: its right answers to school maths questions are
  counted. A file with fewer bits than the MLX file that it is held against can fail, when clearly fewer of its answers are right; `answers_list.py` has the whole
  rule. The check is open as long as something that it needs, such as a count, is missing. While it is open for one of the
  files behind these highest numbers, the row has no green. A number is never green if its file failed the check, if it has a broken reply or too few runs or passes, or if it is an estimate; if such a
  number is the highest, its row has no green. Green does not say that the replies of this row were right. A row that shows only one Decode speed has no
  green either.
- **A few words beside a number** say what to know about it, such as a day that differs, too few runs or an estimate. The number stays, for
  every runtime alike. In **Newest** and **Same day**, a letter beside the Decode speed tells you when **Fastest decode** has
  a timed speed of the same runtime on that row that is more than 5% higher, with another file or program whose answers did not fail the
  check. The note below the table gives that speed and names what changed; **Details** adds the release, the day and what the faster runs lack.
- **Details** in a row opens the release, the file, the day, the settings, the command and the record of its numbers, as far as they were
  recorded. It also says what does not stand beside a number: answers that nobody checked, or that were counted and not compared yet (while the colour is on, such a Decode speed has a * or a letter),
  another program that ran at the same time.
- **A row can be left out of a view.** A message in place of its numbers says when it was first left out. It returns when it passes the checks.
  A drawing error affects just that view. A disputed number disappears everywhere. A view can lose its total or list.
  If every row in a view is left out, a message takes the place of that view.

## When there is a new release

```sh
python3 next/week.py --model qwen3-0.6b --runtime llama.cpp litert-lm --processor cpu --task short-chat
python3 next/week.py --model qwen3-0.6b --runtime llama.cpp litert-lm --processor cpu --task short-chat --clock "Fri 05:30"
```

The first command downloads the programs and model files that it needs and measures the newest available release of each engine. It measures a newer release in turns with the [standard](lists/README.md#what-the-comparison-reads) of this machine.
The newer release becomes the standard once every trial row has two good runs after its last slowdown, with at least 6 hours between their starts. Both must show the same speed against the older release, within the page widths of the two runs. If they do not, another run follows. Four good runs decide in any case. A release that was slower in two runs at least 6 hours apart, with no good run since, gives its turn to a newer one. Without a newer one it is measured again. The speed of reading a prompt of under 100 tokens is left out here. On a Mac, Linux and Windows a trial row of 1,024 tokens decides about that speed. On a phone only the page shows a release that reads prompts more slowly. A command with selectors can leave other trial rows unchecked and the standard unchanged. Without a standard the last completed release takes its place.
Each run builds `mine/page` again from `mine/results` alone. To keep a page with other records there, add `--page mine/weekly`.

On a Mac, `--runtime mlx mlx-swift --processor gpu` measures MLX (Python 3.11 or newer) and MLX Swift (macOS 27 or newer). With Xcode, the first run builds MLX Swift. Without it, the run downloads the program that GitHub's own Mac built from the same sources, when [the release](https://github.com/john-rocky/edge-llm-bench/releases/tag/mlx-swift-programs) has one. Its SHA-256 has to match the one that GitHub gives. You can also carry a program over by hand. On the Mac with Xcode, run `python3 next/releases.py pack mlx-swift 0.33.1 --into swift.tar.gz` and save the SHA-256 it prints. Copy the archive to a Mac without Xcode that has the same benchmark sources and run `python3 next/releases.py take swift.tar.gz --sha256 DIGEST` with that SHA-256.

The command with `--clock` prints a cron line, a launchd file and a PowerShell line (Windows starts that one only while you are signed in). Use the one for your computer to check every Friday at 05:30.

| Exit | What it means |
|---|---|
| 0 | Nothing was measured, no new change was found, or the machine was busy. |
| 1 | Something failed, is waiting or was given up. |
| 2 | Check the command or the lists. |
| 10 | A measurement finished and found a new change. The screen names it. |

## Every night

Run `python3 next/week.py --dry-run` to see which rows of `lists/nights.jsonl` come first on this machine.
Run without `--dry-run` to measure them. The default window is four and a half hours.
Open orders and the first row held over come first. New rows and release comparisons share half a night, then use any time left after the older rows. The first comparison of a night may take longer than that half.
Among the new rows, those of a model that `add.py` has just added come first.
Other rows come back in order of age once 70% of their days have passed.
Leave off the selectors after `--` in the clock example to follow this list.
Explicit model, task, processor, fact or runtime options keep the usual selection from the full lists.

New models can find their own way into the list:

```sh
python3 next/tools/new_models.py --dry-run # network
python3 next/tools/new_models.py           # network
```

It reads which models Artificial Analysis shows for phones and desktops, and adds those that have a LiteRT-LM file, a plain licence and files of a fitting size.
It writes their files and nightly rows to your own `mine/lists`, or with `--shared` to `next/lists`. On a computer that has measured before, the next night takes them first. Every other model of those pages that has such a file is named with the reason.
Once the shared lists have a model that you added this way, take your own lines of it out of `mine/lists`, or its files stand there twice.

When disk space runs short, the nightly list can remove old model downloads, least recently used first, if the publisher still offers them.
It keeps programs, paths you named, linked or changed files, unfinished downloads, anything it cannot verify as its own, files that a measurement is using, and files that a pending row or open order needs.
The list also fetches a model file again when the file changed after its download and no longer has the listed content. The changed file stays beside it as `NAME.changed`.
Set `BENCH_KEEP_FILES=1` before running the list or setting the clock to keep all downloads as they are.

```sh
python3 next/tools/clock.py on --at 02:30 --until 07:00 -- --model qwen3-0.6b --runtime llama.cpp --processor cpu --task short-chat
python3 next/tools/clock.py show
python3 next/tools/clock.py off
```

Run `on` again to change the time or the options. Use local time. An end earlier than the start means the next morning.
The clock uses your launchd agent, systemd user timer, crontab or Windows task. On Windows an administrator's clock starts with nobody signed in, anybody else stays signed in.
On a Mac the clock starts only while you are signed in to its desktop, so sign in there once after a restart. A login over ssh is not enough.
Keep the clone outside Desktop, Documents and Downloads on a Mac. macOS can keep the clock from reading files there.
On Linux the systemd timer starts only while you are signed in. Run `loginctl enable-linger` once, and it starts with nobody signed in.
A Windows laptop has to be on its charger.
The clock does not wake a sleeping computer, and once a night has begun only a Mac is kept awake. Turn sleep off for those hours.
Choose hours in which the computer has no other work. On Linux and Windows, a measurement on the CPU does not count if other programs kept more than about 0.3 of a core busy beside it. The records of that night in `mine/results` say so.
It runs `next/tools/night.py` with the Python that set the clock, and with `BENCH_CACHE`, `BENCH_MINE`, `BENCH_KEEP_FREE`, `BENCH_KEEP_FILES`, `BENCH_SWIFT_RESOLVE`, `BENCH_IOS_SIGNING`, `BENCH_IOS_APPS`, `HF_HOME` and `ANDROID_NDK_HOME` as they were then. See `mine/logs/YYYY-MM-DD.log` the next day.
Add `--wait-with "program arguments"` before `--` to wait for other work. Give a program that exits with 0 when
the machine is ready. If time runs out first, the measurement waits until the next night.
A night ends with 1 if something failed or if time ran out before anything was measured. The last line of its log says which. Otherwise it ends with 0.
A night also waits for another measurement on this machine to end. The clone is updated after both.
An order can include several rows. While time remains and the machine still answers,
the same program runs once after each attempted order.
It has up to ten seconds or the time left in the night, whichever is shorter, to exit with 0. Otherwise the night ends,
finished measurements are kept and sent as usual, and the remaining rows wait until the next night.
Add `--make-room-on-iphone` before `--` in `clock.py on` to let the app remove cached model files this launch does not need.
It starts with the least recently used and records each removal in `events.jsonl`. Without this option it keeps them all.
The missing files must fit with 2 GiB left free. To change that amount, give the iPhone's line in `machines.jsonl` a field such as `"keep_free_gb": 5`.
Use a number from 2 to 1,000,000. One GB is 1,000,000,000 bytes.

The command updates a clean clone by fast forward. It keeps measurements here unless you add **`--send` before `--`**.
That publishes **all** finished sittings of completed or given-up weekly orders in the results folder,
including earlier nights, to the branch this clone follows. Check `git branch -vv`, your Git name and email,
and the contents of the records first. The checks can miss private information. Git must be able to push unattended.
If you cannot push to this repository, fork it on GitHub and send there: `git remote set-url origin https://github.com/YOUR-NAME/edge-llm-bench`.
The clone then gets new lists and programs from your fork, so press **Sync fork**, then **Update branch** on GitHub from time to time.
If a file fails the checks, the log names the sitting to review. After a failed push the next night tries again.
`mine/sent.txt` names what was sent. It is not sent again, also after you take it off the branch.
To run once without changing the clock, start `python3 next/tools/night.py --until 07:00` with the same options. If 07:00 was more than twelve hours ago, it means the next morning. Before 19:00 give the start too, like `--at 18:30`.

To get a page from your fork, allow workflows in its **Actions** tab and choose **GitHub Actions** under **Settings > Pages > Source**.
GitHub keeps workflows with a schedule switched off in a fork. With [`gh`](https://cli.github.com), GitHub's own program, signed in, switch this one on:

```sh
gh workflow enable page.yml --repo YOUR-NAME/edge-llm-bench
gh variable set PUBLISH_PAGE --body on --repo YOUR-NAME/edge-llm-bench
gh workflow run page.yml --repo YOUR-NAME/edge-llm-bench
```

The last line builds the page now. Later, new records build it. Set the variable to any other word than `on` to stop this. The page that is out stays.

A Linux computer counts the right answers that the public page waits for by itself, one file after the other until the time is up:

```sh
python3 next/tools/counts_make.py --results ~/counts --hours 3 --max-gb 4
```

It asks the public page which files wait, and begins with those that are measured beside another file. It counts files of llama.cpp and LiteRT-LM up to 4 GB on the processor, and ends after three hours at the latest. The next run goes on from the replies of the last one. What it downloads goes again with the end of the count. With `--gpu` it counts files of MLX on an NVIDIA card instead. Add `--list` to see the files without counting. [docs/right-answers.md](../docs/right-answers.md) says which programs it needs.

Finished counts of right answers go from several machines to the repository with one command:

```sh
python3 next/tools/counts_home.py --repo ~/counts-clone --machines counts.tsv --hold hold.txt --log counts.log --dry-run
```

`counts.tsv` has one machine a line: a name, a tab, and the folder with its finished counts as `DATE/FILE.jsonl`, such as `me@box:/home/me/counts` or a folder on this machine.
What the newest code of the repository accepts goes in one commit for each machine, together with `next/lists/answers.jsonl` made anew. Leave off `--dry-run` to push it. The log says sent once the commit was seen there.
A count that looks broken waits. The log gives the reason, and the line for `hold.txt` that lets it go once you have read it. `hold.txt` also takes words that no count may say, such as the name of a private machine. It has to be there, and may be empty.
A count that somebody took off the repository does not come back.
Use a clone for this command alone, as each run, a dry one too, sets it to the newest state of the repository.

## When something is wrong

| `make.py` ends with | What it means |
|---|---|
| 0 | The page was written. The command says how many rows were left out, counting each view separately. |
| 1 | The previous page stays in place. A program or required file failed, a check found a problem that could not be isolated, or more than half the rows across all views were left out. |
| 2 | Check the command or the destination folder. |

For `--out mine/page`, the private report is beside the page folder at `mine/page.left-out.json` unless you give `--report FILE`.
A wrong heading or label, a repeated or missing line, an incorrect record receipt or private information stops publication.
The checks run again after each omission. If they still find a problem on the fourth pass, the previous page stays in place.

Without Node the drawn page is not checked, and the screen says so.
The command still ends with 0 and writes the page. That copy is not for publication.

`--out` belongs to this command alone. It refuses a folder that holds anything else.

Where GitHub builds the page, a new set can wait before its numbers go on it: a reply speed more than 20 percent from the page's last number of
the same row, file and release, or a reply with words twice in a row. Its records stay in `results/raw`. `waits.json` beside the page names it,
says why, and says what it needs: a second evening, a person, or nothing more. A second set of another evening within 10 percent of the first
settles it. A computer that sends its own records measures that second evening by itself: its next night moves the sitting from `mine/results` to
`mine/aside`, so its rows are among the first again. A nightly comparison of two releases stays. The next nights repeat it by themselves until it
is decided. A person reads the first garbled reply of a row and file. Once its
number is out with that word beside it, the next ones go by themselves. To decide yourself, add a line to `next/tools/held.jsonl`. `gh variable set READ_FIRST --body on` has a person read the first set of
a program or question on a machine too, and a set of one program whose speed has moved from the page's number or that the page has no number to
lay beside. A page that you make on your own computer shows every set that is in `mine/results`. `next/tools/door.py` has the rules.

## What comes out

`index.html` is the page in one file. It asks no server for anything. `view.json` holds the same numbers for other
programs, `inputs.json` the way of every record, and `watch.json` what became faster or slower from one release to the next.
`pairs.json` is empty while the option `orders` is false; with `orders` true it holds every comparison with its result or the reason why it has none.

## What is in this folder

| | |
|---|---|
| `lists/` | What the program knows: models, files, runtimes, machines, conditions, words and widths. Your own lines go to `mine/lists`. See [lists/README.md](lists/README.md). |
| `read/` | The only place that knows what a record means. |
| `choose.py` | Which number stands where. With `orders` in `lists/options.jsonl` also which two are compared and which one is green. It names no model, runtime or machine. |
| `check/` | Works out every cell a second time and never reads `choose.py`. |
| `for_page.py`, `page/` | Draw the page from `view.json`. |
| `add.py`, `run.py` | Add a model, a file, a runtime, a condition or a machine, and measure it. |
| `plan/` | The list that is written before a measurement, so that a half-finished one is seen. |
| `releases.py`, `week.py`, `watch.py` | Find new releases, measure them on a schedule, and tell when a release became slower or faster. |
| `agree.py`, `export.py` | Lay somebody else's numbers beside the table, and write records for another program. |

## Changing it

Run the tests before and after, each by itself from the top folder, for example `python3 -B next/test_add.py`.
A new model, runtime, condition or machine is a line in a list, never a change of a program.
