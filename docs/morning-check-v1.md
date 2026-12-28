# The morning check

`./bench night-report` (`scripts/night_report.py`) says every morning what the night should have done, what it did, and
whether a person has to act. It only reads. It is usually over within a minute; after five it ends itself, and a sheet that took
more than one says so and where the time went.

## The sheet

`logs/dashboard-job/morning/<date>.md`. Its first line is the answer: `nobody is needed`, `a person is needed (2 new, 1 told
before still stands)` or `nothing new for a person`. Then three things, in this order:

1. **What a person has to do**: every new finding with its command. What costs the next night comes before what waits for a
   post, and that before the rest. One that was told before is a short line with the day it was told; its command stands below.
2. **What the night measured**: the night in one line, its parts, how each device stands in the week, the nights without a
   hand. The whole parts of one state share a line (`whole, on main: s26 t, a; pixel8a b1`), and so do those that go on by
   themselves (`not whole, and taken up again by itself: ...`). A part that waits for a person keeps its own.
   Where the checkout has `scripts/public_files.py`, its line follows: for how many of the files that a number ran it is written
   down where they can be fetched (`not read` when it breaks or takes longer than 20 seconds).
3. **The rest**, folded away (`<details>`): nothing in it is needed in the morning, and nothing is left out of it.

Each part of the night, as it stands in the rest under "2. Ran":

- `s26 t: kept, all 13 rows, on main`, or `not on main yet` with who posts it and the command.
- `s26 a: cut at 03:56, the phone went away; 7 of 18 rows have a record; next: ...`: a part that did not reach its last row, or
  whose rows failed and which the session check did not pass, is not one the night made. The cause is read from the
  job's log of that time and from the logs of the part's own runs: the phone went away, no room on the phone or on this
  computer, a clock held down until the time was over. When neither says it, the line names the log.
- `s26 b1, b2: not begun, ...; next: nothing, the firings take them up by themselves: Wed 12-30 02:00 b1; ...`.

Whether a firing takes a part up again is what the job's own plan of the week says at that moment. A part that is cut and
that the plan counts as measured gets the command that measures it again.

The rest is always in this order:

1. **Should have run**: the firings due and whether each came, and the runs the week's plan held for the night.
2. **Ran**: every sitting with its runs and its ledger verdict; how each phone's evening step ended (it sends the
   missing model files ahead); the week on rented phones; the lines of the other programs (below).
3. **Pages published**: the posts of the night, how many the session check held, how many were pushed and published,
   how old the page is, when the page's own job last ran and what holds it (`logs/dashboard-job/page-job.json`).
   While launchd does not hold that job, a line above the fold says since when nothing here has renewed the page and which
   command switches it on again; after three days it is a call.
4. **What stopped**: each device's lost night with its cause; a firing that measured nothing and why; an evening step that
   never came; a list the schedule names that is not in the checkout (a person, at once); a run a sitting left out though
   it ended ok; every captured session that is not on main, since when,
   why, and what comes next.
5. **Who moves next**: a person, with the one command to type next, for each finding told before; or the next firing, by
   itself.

After the counts comes one line on the fastest public form of each runtime (`methodology/fastest-forms.tsv`,
`scripts/check_fastest_forms.py`): how many numbers are not in it, and what is red. On Mondays the whole list stands there, each
line with the trial that decides it.

After the counts comes one line on the fastest public form of each runtime (`methodology/fastest-forms.tsv`,
`scripts/check_fastest_forms.py`): how many numbers are not in it, and what is red. On Mondays the whole list stands there, each
line with the trial that decides it.

A line for a person ends with `Type:` and one whole command, its folder included, to be copied as it is. Where the part that
stopped names no such command, the line says `no command: look at <file>`. `Then:` says what follows on it.

Then one line per device for the week (done, to come, behind, stopped) and the counts: posts held in seven days, days since
each device's last admitted session and whole rehearsals passed.
A sheet covers everything since the last whole one, at least a day and at most a week.

### In another clone

A clone without `ops/local-paths.json` (and without a copy of it, switches of its own, a line in `logs/dashboard-job/ledger.tsv` or an agent of this repository in launchd)
is not on the computer of the nights. There the check says so and ends with exit 0; it writes nothing and calls nobody.

### New versions

The newest version of every engine (`scripts/release_watch.py`) is asked in a process of its own, which the sheet waits for 30
seconds at most; so are the lines of the table of fastest forms that have to be checked again (`scripts/check_again.py`: under
"Counts").
Under "the makers' defaults" the sheet names settings whose passages read differently or could not be read, so read them with
`python3 scripts/engine_defaults.py`, correct any changed value in `methodology/engine-settings.tsv` and take the row with
`python3 scripts/engine_defaults.py --take ROW`.
A release that a step brings onto the lists by itself, or that a pin or a request names, is a line. Those that no step
has picked up a day after they came out are one call together, and another one only when a further release joins them (or after 14 days).

While a newer version of an engine is on a phone's lists, or one waits for something, everything about it stands in one place
behind the calls: the phones that have it and the runs of the night that measured it, what went wrong, how many of its pairs its
first nights measured, what is missing and why, and whose turn it is. That a run measured all lines of a version stands in its
`SESSION.json` (`releases`); its ledger line names only what did not run whole. A version that is off the lists of a phone stands
there every morning, not among what a person still owes. A file the version does not have for a phone is a line; when a phone got
none for seven days, one call, once. Behind the block stand the falls between two versions that no session with both has settled
(`logs/dashboard-job/open-falls.json`, when it is there); they call nobody.

### Nights without a hand

`Nights without a hand, this week: <phone> 4 of 5, ..., all phones 0 of 5; last week: all phones 1 of 7`, and the empty cells
of the page with how many of them can be measured at all. Last week phone by phone stands in the counts.

A night counts for a phone when a sitting was planned for it, and every such sitting was started by its own firing and ended
ok, and each of its sessions reached main by the sitting's own post, or was held by a named rule and its list was planned
again by itself. It does not count when a person's hand came in between: a sitting of the phone started by hand, a post or a
push by hand, a line in `ops/session-check/allow-list.tsv` that names the session, a line in
`logs/dashboard-job/manual-fixes.tsv` of that time. A planned night on which the phone was held, was gone, got no turn, was
chosen too late for any run, left out a run planned for it, or ended with fewer runs than were planned is lost and stays in
the total. The line a phone's own firing ends with when it finds no time or nothing to start any more (`no room left`, `no part
left to run now`) is no loss by itself: planned is what the job's own plan held at the time the firing began,
without the lists that came into the checkout later. A sitting begun by hand that had the phone when the firing came, so that
the firing measured nothing, makes it a hand's night. What the records do not show is said as "not
known" and never counted as good. A file copied by hand leaves no record but `manual-fixes.tsv`, so without that line the
count is too high.

"All phones" counts a night when every phone that had one planned was good.

## How it tells a failed night from one that is still to come

A sitting that a firing began and that still runs is neither made nor lost: the sheet says what is measured now, its runs
count as to come, and its night is counted when it is over. The same holds for a part of a computer that waits in its timing
queue, and for a session whose post waits for the one before it (for six hours at most). After the last firing of the week a
part that has stood in that queue for a day is not counted on any more. The turn of a computer with days of its own is judged
when its firing has left its line or its time is over (its `release_by`, or the wait and the work the schedule gives it), and
the last turn of a week once more in the week after.

It runs the rest of the week forward with the job's own planning functions: the same order, the same measured lengths, the
same `release_by`. It does that twice, from what is done now and from Monday with nothing done.

- A run that only the first leaves out was lost by a night: the device is **behind**, on the first morning on which the
  week can no longer be made whole.
- A run that the second leaves out as well never had room. That is the plan's shortage and is said once as such.
- A lost night the week still has room for stands in the sheet and calls nobody.
- A run that the last sheet of a week still expected and that did not come stands in the first sheet of the next week, once.

## When it calls

Only for what does not heal by itself: a firing that never came, a phone whose firing time is taken by other work three
nights running, the same failure three times in a week, a run skipped because the phone lacks a side build, a full phone or
disk, a list the phone had no room for on two evenings running, a run left out for the phone's free-space floor or for model
copies that are not on it on two of the nights it was planned for (not where
the phone was gone: then nobody could read them), a phone that is locked
or lacks the bench's app, an evening step that never came while the night may send nothing itself (`no_send_window`), a
launchd agent that is not loaded and whose work nothing else does, a checkout on a commit the job does not start with, two
nights on scripts or lists older than main's, a hold that outlived its time, a session that was held, not pushed or never
posted, a page that was not renewed, a page job that is silent or stuck for more than four hours, or off for three days, a release nobody picked up
within a day, a pin of llama.cpp that is more than 21 days old while a newer one is out, a sign-in of `gh` that has ended
(then no release is seen), a request that waits for a word, or that got it three days ago and no pin names, a release that
was taken up ten days ago and has no request, a week that ends short, a week on rented phones that did not start, did not end
or brings no result.

A night can end well with less than was asked for, and say so in a note or a log alone. The sheet reads these:

- The check for drops in speed (`scripts/regression_watch.py`), which every post starts over its sittings, ended with an
  error. The results are out, but no drop of that night gets its second run. A person is called, with the check's words and
  the command that shows the error whole, and the sheet has it every morning until a post's check works again. That post
  then looks into the sittings of the last seven days that had none.
- A second run that two sittings did not bring, or that could not be prepared: a person, with the command that measures it. One
  that found no turn in seven days is a line, because the week's own list measures it again.
- Rows of the set that stand in no part of a phone, so that no night measures them: a person.
- A run whose flag `scripts/run_flags.py` does not know, so that no number counts it: a person, once for each flag. When the
  session is held for it, it is named with the session alone.
- A check of the page that `tools/nightly-skip.json` leaves out: a line under the pages.

A session that was measured, admitted and is not on main is always named, whatever the reason; when nobody has written a
reason down, that is the finding. (A sitting run by hand from a list that is not the week's stands in the sheet only, unless
its push was refused: whoever ran it was there.) What the check before the push stopped is named each day until it is out,
with the file that holds the words of that check; the next sitting stopped for the same cause adds its name and makes no
second call. A checkout that measures and has no `ops/autopilot/switch.local.json` (the file with the switches git never
carries) stands before everything else: its nights look good and nothing of them leaves the computer. Where the owner left
the push off in that file, the sheet says what stayed here; when something has waited for more than six hours, a person is
called, with the command that switches the push on and the posts that follow.

The firings come from the slots of `schedule.json`: the shared one, and each phone's own where a slot names it. A phone's own
firing is asked for from the day its launchd agent was put in place; the nights before that belong to the shared one. One
that left no line and no choice is named with its phone and its time.

Every agent that `scripts/dashboard_plists.py` makes for this checkout is asked for in launchd, the evening steps too. One
that is not loaded stands in the sheet; a person is called when nothing takes its work: the shared firing takes a phone, but
no computer, and a night with a `no_send_window` sends no model file itself.

The firings run the scripts and lists of this checkout, so it is compared with main as the server has it (`scripts/`,
`matrices/`, `ops/`; what is new there is fetched, no branch moves). Commits that stood on main before the last evening step
and are missing here are a line of the sheet, and a person's after a second night. The same holds for a commit that only
this checkout has.

A night is judged by its own records alone. Whether anybody read a call, or was there to read it, changes no verdict and no
count.

What only tells how things stand never calls. What asks for a deed calls once, with everything it asks for:

- The same finding is called once, again when it says something new, and again after seven days if it still stands (a release,
  a pin: after 14; a week with less room than the one before: after 28). It leaves by itself when its cause is gone.
- Where the records name the cause, the cause is called and not what it hit. For a session held by the check before the post
  that is the row the check names in `REVIEW.md`: the next session held for the same row stands in the sheet only, for seven
  days. One rule that held three sittings of two phones within a week is one thing, because no phone can be its reason. For a
  cut run it is how the sitting ended, and from the third one on the failure that repeats. A held session that names nothing
  is called each time.
- What follows from something that was called makes no call of its own: the runs a week loses because a phone does not
  answer or because of a failure already called, the runs cut by it. Two findings of one morning with one cause are one call.
- A week that ends without a run because its nights were too short, because the phone was in use, because one firing came too
  late for every run left (two such nights in a week are a call), or because one night
  lacked its model copies (a second such night is a call of its own), is a line: the next
  week's nights begin with it. When a second week in a row ends without the same run, that is a call, on Monday. With no
  reason on record it is a line while a night is left that may still make it, and a call after the last one.
- A push that found no network is a line on its first morning, because the next post takes the commits along.
- A newer version of a runtime that the job took off the lists of a phone is a line above the fold: the phones, why, how much
  slower it was, its rows. The job did it by itself and the pinned version stands, so nobody is called. `./bench dashboard-job
  <phone> --try-beside <version>` gives it another try. There is a call when more than one version was taken off within seven
  days (then something else is wrong), and for a version that broke off on three nights of seven and that the job did not take
  off. One left out for the rest of one night, or that found no time left in it, is a line. One whose build is not registered
  for a phone is a call, once for each version and phone.

The runs
a phone loses in a week are told at the first one, and again when they have grown to two, four and six, or when another run
is lost in the place of one that was made after all. A list that came into the checkout in the running week is none of them,
and neither is an old run it leaves no room for: both stand in the sheet. What the week never had room for, also when no
night is lost, is a line as well: it is known from the schedule. A person is called when a phone leaves out more than in any
week before with the same schedule and the same lists. A list that takes longer than any firing of its phone has never
starts, in no week: that is a call.

A question to a phone that got no answer in time says nothing about the phone: the sheet says so in one line and nobody is
called, unless the night's own firing did not find it either. A phone under its free-space floor is a person's when the room
is short even without the model copies the job takes off itself.

The week on rented phones (`./bench cloud-week`) is read from what it leaves on this computer: the launchd agent of its
timer, the log of that agent, and the `SESSION.json` files of its results folder (state, dollars). A first look at a release whose
pinned version gave no speed is one entry in the sheet of the next morning: it was paid and says nothing.

### The news of the week on rented phones

Whichever computer ran the week, it leaves its state and its results in the bucket. `scripts/week_news.py` reads them there and
puts at most seven lines into the sheet, under "Ran":

- One line says how the week stands: over, under way, not finished, or not begun, with its hour, what it cost, how many
  numbers changed and how many are not decided yet. It stands in every sheet.
- The short text of the newest run (at most five lines) stands in the first sheet after it, and in the next one again when that
  sheet was not written or the text did not come in time. Later sheets name the day of the sheet that holds it.
- While the dashboard job's own weekly run on rented phones (`ddp_weekly`) goes on beside the week, one line says that both are
  paid.

A person is called for

- a week no daily start has begun in its time,
- a run no daily start has gone on with for 27 hours, or one that is not over 51 hours after it began though they go on with it,
- three tries in a row without a number,
- a list its limit has cut three weeks in a row: the rows at its end are never measured,
- a week that ended without one of its parts three weeks in a row,
- a run that is over and has no page or no text,
- a week that could not be read on three mornings in a row.

Where this computer's own timer starts the week and its log is a finding already, there is no second call that a week does not
begin or get on.

A week is due as many days after the last one as its settings say (7). The daily start that begins it may come 3 hours late,
and up to 12 hours more when the last two weeks did not begin at the same hour, because a week may begin half a day before
its time. Until then the line says that it is due and by when a person is called.

It asks with the key `gcloud` has on this computer, the one `android/ddp/run_ddp.py` uses, and only reads. The morning check asks in a
checkout that has a switch file of its own (`ops/autopilot/switch.local.json`); in any other it says nothing of that week. No key, no network, no
right or no week in the bucket is one line and no call. Three mornings in a row on which the week was not read are a call,
because one that never begins would go unseen: once for each cause, with the command to type. The sheets of the days before are
counted, and one good morning begins the count again. The check starts it first and goes on; when it comes to this part, it
waits 5 seconds at most, whatever hangs. The numbers go into the sheet alone. The call holds none, and where `CI` is set
the bucket is not asked.

`python3 scripts/week_news.py` prints the lines of now, `--fetch DIR` copies the state and the results of every run into a folder:
`./bench page --results DIR` builds the page from it.

## Set up

In `ops/local-paths.json` (untracked):

- `morning_call`: a shell command that gets the text on its standard input. Without it the text is printed, and
  counts as told only on a terminal: a line in a log has told nobody. When the command ends with an error, or there is none, the
  call counts as not made: the sheet begins with `nobody was told`, `morning/FAILED` gets a line, the exit code is 1,
  `last.json` has `"sent": false` (`true`: it went out; `null`: there was nothing to tell), and the next morning makes it again.
- `timers_off`: the agents that are not loaded on purpose, by what follows the common part of their label, with spaces between
  them (`pixel11pro pixel11pro.evening`; `shared` for the one without, `page-job` for the page's own). The sheet asks for none of them.
- `phones_lent`: the phones that are lent out, by their key in the schedule, with spaces between them. One that does not
  answer is called for as any other, but is never told as something nobody takes up. After more than 14 days the sheet has
  a line with the first morning its name stood there.
- `switch_back`: the command of a tool that switches the push of this checkout off for a while and puts the old file back.
  A call for a push that stays off names it first, and the bare switch after it.
- `morning_call`, `mac_timing_lock`, `coreai_bundles`: what the job does without one of these keys is less, and it does not say
  so. The sheet has one line with those that are missing and what is off.
- `version_requests`: the folder for the requests of new releases, outside this checkout. Without it the sheet cannot name the
  command that prepares one.
- `switch_place`: the command that puts `ops/autopilot/switch.local.json` in place on this computer. Without it a plain one
  is named that turns the pushes and the publishing on.
- `checkouts`: the folders of other checkouts of this computer that measure. Their ledgers and sessions are read too. The
  phones fire by themselves from this checkout alone, so a phone's sitting there counts as one by hand. The Mac's job also looks
  there for a program that holds this checkout's code when its own does not (`scripts/mac_build.py renew`).
- `page_clone`: the page job's own clone of the page, when there is one: the page's age is read there.
- `switch_page`: the command of a tool that switches the page's own job on again, on a computer that has one. Without it the
  sheet names the lines that put its launchd agent in place.
- `cloud_week`: `{"bucket": "gs://...", "name", "first", "start"}`, each of them optional. `bucket` (default:
  `gs://<gcloud's project>-devicerun`) and `name` (`week`) are those of the week's own settings. `first` is the day of the first week
  (`YYYY-MM-DD` or `YYYY-MM-DD HH:MM`): without it a first week that never begins is a line and no call. `start` is the command
  a person types when no daily start begins the week (default: the one that switches the workflow
  `weekly-phones.yml` on and starts it, or the timer of this computer where there is one).
- `morning_marks`: files another program leaves when it stands still and says no more about, as a list of
  `{"name", "files": a pattern, "hours", "step"}`. Each file older than its hours (24) is a finding: since when, its first
  line, and the command `step` (`{file}` is the path); without one, the file to look at.
- `morning_logs`: other programs whose lines belong in the sheet, as a list of
  `{"name", "log" or "ledger", "last", "silent_hours", "person": {word: days}, "step", "start", "errors"}`. `step` is the command for a
  line that needs a person, `start` the one for a program that is silent. A line of a log is
  `<date> <time> <what> <step> <text>`. Whether a program runs is judged by the time of its last complete run (`last`: a
  file that starts with that time), never by an error that is not there. `errors` is the file its errors go to: the last line in it
  since that run is what a silent program says when its log gives no reason.
- `morning_asks`: programs of this computer that are asked each morning whether a person has something to do, as a list of
  `{"name", "command", "step"}`. One that ends with 1 is a finding with its last line, and `step` is the command that belongs to it;
  0 and 2 (not known yet) are nothing; any other end, or no answer in 20 seconds, is a line and no call.
- `morning_programs`: the other launchd agents of this computer that feed the bench, as a list of
  `{"label", "name", "log", "hours", "longest"}` (`scripts/standing.py`). All of them well is one line. A person is called for one
  that launchd does not know, for one whose last run ended with an error on two mornings in a row, for one whose `log` was not
  written for longer than its `hours`, and for one whose run takes longer than `longest` hours: launchd starts none beside it.
  `log` is a file that every run writes to; a program without one is judged by launchd alone.
- `morning_dates`: the things that end on a day (a signing, a certificate, a price), as a list of `{"name", "date":
  "YYYY-MM-DD", "do", "step"}`. One line names the next one. A person is called 21 days before the day, 7 days before, and on it,
  with `do` in words and `step`, when there is one, as the command.

The launchd agent is `ops/dashboard-v1/com.edge-llm-bench.morning-check.plist.template` (its header has the commands).

## What it reads from other parts

Each of these may be missing; the check then says what it knows without it.

| from | what |
|---|---|
| `scripts/switches.py` | whether a checkout's own switch file is valid |
| `scripts/week_news.py` | how the week on rented phones stands, and its short text |
| `logs/dashboard-job/page-job.json` | the last run of the page's own job |
| `logs/rehearsal/passes.tsv` | the whole rehearsals that passed, one line each |

The weekly job changes no setting of a phone, so there is none to put back and none is checked here. A step that ever changes
one has to say in its ledger line what it left (`by a person: <the exact step>` is read from there).

## What nobody takes up

`morning/last.json` keeps whether the call went out (`sent`: true, false, or null), the weekly record and whether
the report wrote `W` (`standing`). On a morning that needs a person, it writes `W` if a finding is at least three days old
or four of the last seven mornings needed a person, including today. A missing sheet adds nothing. An unsent
call gives `N`. At least seven days separate new letters of `W`. If no reading began between a `W` and the
next sheet, the sheet repeats it in the same week. The morning check reads the public list of starts on GitHub.
If the list cannot be read, the letter repeats on at most two mornings in a row.

`morning/since.json` keeps each finding's first day across calls, changes of wording and changes of cause. After
more than two days away it starts anew (seven for a computer's turn of the week). Findings that stand by their
nature and silent findings such as phones held or lent out are left out. Requests and releases that nobody
takes up have one `W` each, three days after they first appear or the first morning the weekly limit allows.
A failed check leaves `morning/broken.json` (`at`, `sent`), which the next whole report removes.

## An input that cannot be read

Each file and each source is read by itself. One that is there and cannot be read (a `SESSION.json` or another JSON file that
is cut off, empty, or holds `null` or a list; a file or a folder nobody may read) costs one line and one call, which names the
file and what is wrong with it, and the rest of the sheet is made without it. More than six at once: the last finding says how
many more there are and names twenty of them. One byte in a log or a table that belongs to no letter is read as one odd sign,
and nothing else changes.

- The runs of a session whose `SESSION.json` cannot be read are not counted until it can. The nightly job takes such a sitting
  for a run by hand that covers the whole week, or stops at it, so that file is repaired the same day.
- An entry of `morning_logs` or `morning_marks` without its name, or with hours that are no number, is named by its place in
  the list. The other entries count.
- `ops/local-paths.json` holds the way a person is called, and the phones and timers that are off on purpose. Every whole
  report keeps a copy of it, `morning/local-paths.json`. While the file cannot be read, holds no key or is gone, the check and
  its guard use that copy, and the call says how to put it back. The same when `morning_call` alone is lost from it, as by a
  typing error; `"morning_call": ""` turns the calls off on purpose. Before the first whole report there is no copy: then the
  call is printed only, and `morning/FAILED` says so.
- `origin/main`, or the newest releases, unread on one morning is a line: the net comes back by itself. From the third morning
  on a person is called, and again after seven days.
- When the records (`results/summary/device-runs.csv`) cannot be read, are gone or are empty, no phone is called behind: what
  the week lacks is not known.
- Without the schedule there is no sheet, and the call names that file.

## When the check itself fails

The agent and `./bench night-report` start it through `scripts/night_report_guard.py`, which imports nothing of the
repository. What goes wrong inside the check it says itself; a check that does not load (a syntax error in it or in a script
it imports, a file that is missing) or that hangs is told by the guard: a line in `morning/FAILED` with the file and the
line, and one call. A module of the table above that does not load costs its own words only, and a person is told which one
it is.

It leaves a line in `morning/FAILED` and no new `morning/last.json`. The shared firing ends with `night_report.py
--if-missed`, which makes the report when the last whole one is more than 26 hours old, so a check whose agent is not loaded,
or that broke, is made up for the next night. A file that cannot be written, as on a full disk, does not stop the call. The
firing starts it and does not wait for it (its lines are in `logs/dashboard-job/morning-check.out`): as long as a firing
lives, every post takes it for a sitting. A check that broke calls a person about itself the same morning, once. All its
questions to the machine together get 50 seconds of its 300, and what did not answer is one line of the sheet, so a hanging
`adb` does not cost the sheet. The call gets 60 seconds. With 50 seconds of questions and a 59-second call, the 300-second
budget leaves 191 seconds for the rest of the report. The guard allows the report process 420 seconds, and gets up to 60
seconds for its own call if the report fails without making one. The check in turn sees a shared firing that never came: each
watches the other. What neither sees is a computer that is off; GitHub does (next part).

After the sheet is written, the call made and the heartbeat started, the guard runs
the optional comparison table renewal once a day (`renew_lines`, off by default).
It has two hours of its own. Its line closes the sheet and appears again the next
morning. Three failed mornings in a row call for a person.

## From outside: is the computer alive?

GitHub looks twice a day, at 04:07 and 12:07 UTC. It starts such runs when it has room, sometimes hours later; what a late
look calls red does not change, because the ages are counted from the times in the file it reads. The workflow
[still measuring](https://github.com/john-rocky/edge-llm-bench/actions/workflows/still-measuring.yml) reads the small file this
computer leaves on the branch `heartbeat` (when the check last ended, whether its call to a person could be sent, when a night
last began) and the dates of the newest records on main. It is red too when only the computer itself still brings records and no
phone has one for a week; one phone alone is named in a warning after a week. A red run says in a sentence what is wrong and what to look at first;
its red job is called by what is wrong ("no morning check for 48 hours"). When it is red stands at the top of
`.github/workflows/still-measuring.yml`. Green says that the computer is alive, not that nothing waits for a person: a finding
that has stood for days turns the look red on one day and then on every seventh, also when nobody has done anything about it.

- **Whom a red run reaches.** GitHub mails the account that last changed the two `cron` lines, if the notification settings of
  that account ask for failed workflows (Settings, Notifications, Actions). Everybody else finds the run in the Actions tab.
  GitHub's documentation promises the status of the run in that mail, not the name of the job: the run behind it has both.
- **Does the mail arrive?** `gh workflow run still-measuring.yml -f trial=true` is red on purpose, and GitHub mails whoever started it.
  The scheduled runs have a road of their own (the line above): `gh variable set WATCH_PAUSED_UNTIL --body trial` turns the next
  one red on purpose, and `gh variable delete WATCH_PAUSED_UNTIL` ends that. The red job is called "a trial of the mail".
- **A planned pause.** Give the repository variable `WATCH_PAUSED_UNTIL` a date, at most 14 days ahead:
  `gh variable set WATCH_PAUSED_UNTIL --body 2027-01-10`, or on GitHub under Settings, Secrets and variables, Actions, Variables.
  Until that day old times do not count, nor does a call from before the pause; from that day on they count again by themselves.
  Give it the day after the first night back: on the morning of that night there is no new time yet.
  After a rest of more than a week it is red, under the name of the phones, until one of them has a new record.
- **By hand.** `gh workflow run still-measuring.yml`, or with `-f now=2026-12-25T18:00Z` as of another time.
- **When it stops itself.** GitHub switches the schedule of a public repository off after 60 days without activity;
  `gh workflow enable still-measuring.yml` switches it on again.

## Seen from outside

A computer that is off tells nobody, so one small file is kept where it can be read without it: `heartbeat.json`, on the
branch `heartbeat` of this repository, which holds nothing of main. It holds the number of its form, when the check last ran to its end
(`check_ended`), how that run's call to a person stands (`call_sent`) and when a firing of the night last began
(`night_started`; a start by hand in the day is none), each time with its offset. The call is one letter: `Y` it went out,
`N` it did not, `W` something waits for a person, `-` nothing
new to tell. A refused push leaves a `W` in the local outbox. An `N` goes first and leaves the `W` pending. A `W` goes ahead
of a `Y`. When two weekly findings wait, the newest covers the older one and the sender logs both. A delivered `W` stays
visible for that check. A time only moves forward: after a check that broke, the old one stays, and that is the sign. Either
time older than 48 hours, an `N` or a `W` means that somebody has to look. The check starts `scripts/heartbeat.py --send` as its last
act and does not wait for it. That process looks for a moment without a timing run on the computer, for three hours at most,
and then sends all the same; it makes its commit without the checkout's files, index or branch, never touches `main`, and
ends by itself. Refused, away or broken, it leaves a line in `logs/dashboard-job/heartbeat.log`, and no night, no post and
no check changes for it. It is off until `ops/local-paths.json` of the one checkout whose timer makes the check names the
branch (`heartbeat_branch`), and while that checkout pushes nothing (`push_bench`); it never makes the branch. `python3
scripts/heartbeat.py --show` says what the local report holds now and how the last sends ended.

## One line per night

Beside that file lie two small tables, for whoever wants to check that the nights run without a hand:
[runs-nights.tsv](https://github.com/john-rocky/edge-llm-bench/blob/heartbeat/runs-nights.tsv), the nights of this computer's
own schedule, and `runs-cloud-week.tsv`, the week on rented phones. A line is a night of one kind of machine. A line of the week
is one run, with the reasons of [cloud-week.md](cloud-week.md#one-line-per-run); the morning check takes it from the week's bucket
when it reads the week's news there. So what the table says of a night holds for a run too:

| column | what it says |
|---|---|
| `day` | the day it ended, in UTC (a night in Japan ends on the UTC day before) |
| `machine` | `lab phone` (a phone or an iPhone that lies here), `cloud phone` (a rented one), `Mac`, `Windows PC`, `Linux`; two of them with a comma |
| `started_by` | `schedule`: a timer started every run of it and nobody helped. `person`: somebody started or helped one, or nothing says who started it |
| `ended` | `complete`: every list that was started ended by itself, on every machine of that kind (one that was cut and ran again to its end in the same night too), and no run failed before it got to its list. Else `stopped: ` and one of eight reasons |
| `rows` | how many rows of the lists got a number; one that was measured twice counts once |

The reasons: `not reachable`, `too warm`, `no free hour` (another use of the machine went first, also in the middle of a list),
`file missing`, `engine did not start`, `time limit`, `did not start` (a timer that came on earlier days did not come; one that has not come once is not named), `cause not known`. A night that
left lists for a later night, as planned, is `complete`. A machine that had nothing left to measure has no line, and what a
phone measures by day belongs to none. A line that stands is never changed. A phone that was busy at a later start keeps `complete` when its lists had ended. On the Mac, the
Windows PC and Linux each run is a list of its own, and the ledger does not name the list of a run that found the machine busy
or had too little time left to start: such a night says `stopped: no free hour`, also when that list ran later the same night.
`rows` counts what was measured; the checks before a number is shown may hold some of it back, so
the page can have fewer.

`scripts/run_lines.py` makes the lines from the ledger, the job's notes of who started what
(`logs/dashboard-job/started-by.tsv`) and the records; nobody writes one by hand. It cannot see a hand that leaves no trace:
whoever helps a night while it runs, by freeing a phone for example, types `python3 scripts/run_lines.py --helped "lab phone"`,
and that night's line says `person`. A day gets its lines on the first morning after it is over in UTC. They go out after the
heartbeat, in a push of their own, so nothing that stops them holds it back. `--show` prints what would be added. Off until
`ops/local-paths.json` names the first day (`run_lines_from`).

## As of another day

`--at "YYYY-MM-DD HH:MM" --probes FILE` runs it as of another time, with the answers of the live machine (launchd, phones,
main, page, releases) given in a file. `scripts/night_report_selftest.py` has a case for every rule.
