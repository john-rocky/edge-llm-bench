# The morning check

`./bench night-report` (`scripts/night_report.py`) says every morning what the night should have done, what it did, and
whether a person has to act. It only reads, and it ends within a minute.

## The sheet

`logs/dashboard-job/morning/<date>.md`, always in this order:

1. **Should have run**: the firings due and whether each came, and the runs the week's plan held for the night.
2. **Ran**: every sitting with its runs and its ledger verdict; how each phone's evening step ended (it sends the
   missing model files ahead); the lines of the other programs (below).
3. **Pages published**: the posts of the night, how many the session check held, how many were pushed and published,
   how old the page is, when the page's own job last ran and what holds it (`logs/dashboard-job/page-job.json`).
4. **What stopped**: each device's lost night with its cause; a firing that measured nothing and why; an evening step that
   never came (it calls nobody, the night sends the files itself); every captured session that is not on main, since when,
   why, and what comes next.
5. **Who moves next**: a person, with the exact step; or the next firing, by itself.

Then one line per device for the week (done, to come, behind, stopped) and the counts: posts held in seven days, days since
each device's last admitted session, whole rehearsals passed. A sheet covers everything since the last whole one, at least a
day and at most a week.

### The first line: nights without a hand

`Nights without a hand, this week: <phone> 4 of 5, ..., all phones 0 of 5`, for this week and the last, and the empty cells
of the page with how many of them can be measured at all.

A night counts for a phone when a sitting was planned for it, and every such sitting was started by its own firing and ended
ok, and each of its sessions reached main by the sitting's own post, or was held by a named rule and its list was planned
again by itself. It does not count when a person's hand came in between: a sitting of the phone started by hand, a post or a
push by hand, a line in `ops/session-check/allow-list.tsv` that names the session, a line in
`logs/dashboard-job/manual-fixes.tsv` of that time. A planned night on which the phone was held, was gone, got no turn, or
was chosen too late for any run is lost and stays in the total. What the records do not show is said as "not known" and never
counted as good. A file copied by hand leaves no record but `manual-fixes.tsv`, so without that line the count is too high.

"All phones" counts a night when every phone that had one planned was good.

## How it tells a failed night from one that is still to come

It runs the rest of the week forward with the job's own planning functions: the same order, the same measured lengths, the
same `release_by`. It does that twice, from what is done now and from Monday with nothing done.

- A run that only the first leaves out was lost by a night: the device is **behind**, on the first morning on which the
  week can no longer be made whole.
- A run that the second leaves out as well never had room. That is the plan's shortage and is said once as such.
- A lost night the week still has room for stands in the sheet and calls nobody.

## When it calls

Only for what does not heal by itself: a firing that never came, a phone whose firing time is taken by other work three
nights running, the same failure three times in a week, a run skipped because the phone lacks a side build, a full phone or
disk, a list the phone had no room for on two evenings running, a checkout on a commit the job does not start with, a hold
that outlived its time, a session that was held, not pushed or never posted, a page that was not renewed, a
page job that is silent or stuck for more than four hours, a release nobody picked up within a day, a request that waits
for a word, a week that ends short.

A session that was measured, admitted and is not on main is always named, whatever the reason; when nobody has written a
reason down, that is the finding. (A sitting run by hand from a list that is not the week's stands in the sheet only, unless
its push was refused: whoever ran it was there.) A checkout that measures and has no `ops/autopilot/switch.local.json` (the
file with the switches git never carries) stands before everything else: its nights look good and nothing of them leaves the
computer. Where the owner left the push off in that file, the sheet says what stayed here and nobody is called.

The firings come from the slots of `schedule.json`: the shared one, and each phone's own where a slot names it. A phone's own
firing is asked for from the day its launchd agent was put in place; the nights before that belong to the shared one. One
that left no line and no choice is named with its phone and its time.

A night is judged by its own records alone. Whether anybody read a call, or was there to read it, changes no verdict and no
count.

The same finding is called once, again when it says something new, and again after seven days if it still stands (a new
release: once). It leaves by itself when its cause is gone.

## Set up

In `ops/local-paths.json` (untracked):

- `morning_call`: a shell command that gets the text on its standard input. Without it the text is printed. When it ends with
  an error the call counts as not made, and the next morning makes it again.
- `switch_place`: the command that puts `ops/autopilot/switch.local.json` in place on this computer. Without it a plain one
  is named that turns the pushes and the publishing on.
- `checkouts`: the folders of other checkouts of this computer that measure. Their ledgers and sessions are read too. The
  phones fire by themselves from this checkout alone, so a phone's sitting there counts as one by hand.
- `page_clone`: the page job's own clone of the page, when there is one: the page's age is read there.
- `morning_marks`: files another program leaves when it stands still and says no more about, as a list of
  `{"name", "files": a pattern, "hours", "step"}`. Each file older than its hours (24) is a finding: since when, its first
  line, and the step (`remove {file} when repaired`; `{file}` is the path).
- `morning_logs`: other programs whose lines belong in the sheet, as a list of
  `{"name", "log" or "ledger", "last", "silent_hours", "person": {word: days}}`. A line of a log is
  `<date> <time> <what> <step> <text>`. Whether a program runs is judged by the time of its last complete run (`last`: a
  file that starts with that time), never by an error that is not there.

The launchd agent is `ops/dashboard-v1/com.edge-llm-bench.morning-check.plist.template` (its header has the commands).

## What it reads from other parts

Each of these may be missing; the check then says what it knows without it.

| from | what |
|---|---|
| `scripts/switches.py` | whether a checkout's own switch file is valid |
| `logs/dashboard-job/page-job.json` | the last run of the page's own job |
| `logs/rehearsal/passes.tsv` | the whole rehearsals that passed, one line each |

The weekly job changes no setting of a phone, so there is none to put back and none is checked here. A step that ever changes
one has to say in its ledger line what it left (`by a person: <the exact step>` is read from there).

## When the check itself fails

It leaves a line in `morning/FAILED` and no new `morning/last.json`. The shared firing ends with
`night_report.py --if-missed`, which makes the report when the last whole one is more than 26 hours old, so a check whose
agent is not loaded, or that broke, is made up for the next night. Without a whole report for that long it calls a person
about itself, once. The check in turn sees a shared firing that never came: each watches the other. What neither sees is a
computer that is off.

## As of another day

`--at "YYYY-MM-DD HH:MM" --probes FILE` runs it as of another time, with the answers of the live machine (launchd, phones,
main, page, releases) given in a file. `scripts/night_report_selftest.py` has a case for every rule.
