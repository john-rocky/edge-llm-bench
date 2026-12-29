# Which change made it slower? A one-page guide to `./bench bisect`

You have two LiteRT-LM versions and one row (model, prompt, CPU or GPU) with a lower speed on the newer one. `./bench
bisect` launches builds in turns on one Android phone and searches for the commit behind the drop. It names a commit only
when the newer version **without that commit** is fast again, in two separate sessions. Otherwise it says what it could not
show. It writes files for you to read and sends nothing.

**Do not use it** for a drop you saw once in numbers of different days: run step 2 below first, it may be gone. It does
not search other engines, iPhones or Macs. For an answer that changed instead of a speed, see the second half of the
[reference](engine-bisect-v1.md).

As of 2026-12-23 it was checked with made-up phones only: no session on a real phone, and no finished search build.

## What you need

| for | you need |
|---|---|
| the plan | this repository, Python 3.9 or newer and the two clones below |
| a session | a cloud phone, billed to your project: steps 1 and 2 of [ddp-phone.md](ddp-phone.md). Or a Galaxy S26, a Pixel 8a or a Pixel 11 Pro on a USB cable (`--route adb:s26`, `adb:pixel8a`, `adb:pixel11pro`): it needs `adb`, and the first try says which file wants the phone's serial number |
| the search for a commit | a Linux machine with git, git-lfs, bazelisk, python3 and an Android NDK: one you reach by ssh, or the one you sit at with `--build-host local` |

```bash
git clone --filter=blob:none --no-checkout https://github.com/google-ai-edge/LiteRT-LM ~/src/LiteRT-LM
git clone --filter=blob:none --no-checkout https://github.com/google/XNNPACK ~/src/XNNPACK
```

## Three steps

**1. The plan.** Nothing is measured, built or billed. `:68` is the line of the row in the cells file; `--metric` is
`prefill` (prompt speed) or `decode` (reply speed). If `./bench digest` or a cloud week found a fall that this search can
take, the text prints the command for it under "Slower". It names the file with the fall in place of the row and the versions:
`.dashboard/history/changes.json:2` is the second fall of that file. Without a number the command takes the only fall, or lists them when there are several. After `./bench digest --results <folder>` the file is
`<folder>/page/changes.json`.

```bash
./bench bisect matrices/dashboard-text-v1.cells:68 --good v0.18.0 --bad v0.19.0 --metric decode \
    --route ddp:m1q-36 --src "$HOME/src/LiteRT-LM" --clone XNNPACK="$HOME/src/XNNPACK" \
    --campaign my-search --dry-run
```

If the plan says a release has no entry in `android/engine-pins.json`, run `git pull` to get newer entries and try the plan again.

It prints the price and the minutes of a session, the libraries that changed between the two versions, and how many sessions,
phone minutes and builds the whole search may take. That can be more than a day of phone time: read it before you go on.
With a phone on your own cable (`--route adb:<key>`) the same lines come before the first session too, and say that the search takes the phone.

**2. One session: does the drop come back?** The same command with `--max-sessions 1 --go` in place of `--dry-run`. The answer is
the line under question 1. Exit 8: there is no drop, or the two versions did not do the same work. The line says which, and you are done. Exit 1 with "too small to decide in one session": the text says how
large a drop may still be there. If that much matters, measure once more with `--turns 6` and a new `--campaign`; the same command only
reads the first session again. On exit 5, look for `stopped:` after the timestamp. If it mentions `--max-dollars`,
the next session may cost more than your limit. If the first question comes up again or the caches need to match,
repeat with `--max-sessions 2`. Go on with step 3 once the drop is confirmed. With any other exit the last line gives the code. When that line is
`BISECT_DONE`, `BISECT.md` says what was found. After `BISECT_STOP`, the line itself gives the reason.

`--go` is your word that a billed session, and later a build, may start. Whether a version is slower is decided by one rule,
`scripts/changed.py`; until it has, this tool says "lower in this session, not decided yet" and spends nothing without `--go`.

**3. The search.** The same command again with higher limits and your build machine. On a cloud phone it stops before it costs more
than 20 dollars and says what it has cost. Whether it may cost more is for you to decide, with `--max-dollars` in the same command.
The search reads the first session from disk and goes on from there. After a break, start the same command again. Keep
`--campaign`: without it the name holds the date, and the next day a new search would start.

```bash
    ... --campaign my-search --go --max-sessions 25 --max-builds 20 \
    --build-host <ssh name> --build-work <folder there> --build-ndk <NDK folder there>
```

## An example, with made-up numbers

The self-test's made-up phone. Versions, speeds and commits do not exist. v1.3.0 replies more slowly than v1.0.0, and `scripts/changed.py`
had said so; the search took 10 sessions and 10 builds. This is what it printed, shortened:

```text
1. Does the drop come back in turns on one device?
  v1.3.0 against v1.0.0: -18.1 % (margin 5.7)
  ruled out: our own build (both made with NDK of the same compiler, clang 20.0.0)
4. Between which releases?
  in turns: v1.0.0, v1.1.0, v1.2.0
  older to middle +0.4 % (margin 3.5), middle to newer -15.9 % (3.5): the speed changes between the middle and the newer build
5. Is it XNNPACK or the rest of the tree? The newer tree with the older one's XNNPACK
  ruled out: XNNPACK (putting the other version's in place does not move the speed)
litert_lm: 14 commits between the two
10. v1.3.0 without litert_lm cbfa792c0: is the speed back?
  older to middle -0.9 % (margin 3.7), middle to newer -14.9 % (3.7): the speed changes between the middle and the newer build
11. v1.3.0 without litert_lm cbfa792c0: is the speed back once more?
  older to middle -0.2 % (margin 3.6), middle to newer -15.0 % (3.6): the speed changes between the middle and the newer build
commit: litert_lm cbfa792c00d2357f50c7fe0cdb2f221a229d7bf0 (2026-12-23, Engine change 21)
```

How to read it: each step launches an older, a middle and a newer build in turns, and the drop sits on one side of the
middle one. In steps 10 and 11 the middle build is v1.3.0 without the commit. It is as fast as v1.0.0 (-0.9 % and -0.2 %, inside
the margin), and v1.3.0 is slower than it by 15 %. That is the proof, twice.

## When it is not proven

Here the search ended at the same commit, but taking it out did not help:

```text
10. v1.3.0 without litert_lm cbfa792c0: is the speed back?
  older to middle -16.7 % (margin 3.7), middle to newer +1.3 % (3.7): the speed changes between the older and the middle build
candidate: the search ended at litert_lm cbfa792c00d2357f50c7fe0cdb2f221a229d7bf0 (2026-12-23, Engine change 21), but v1.3.0
with it taken out has the same speed as before: it is not the cause, or something later is a cause as well. It is not named
```

**Do not report a commit from any line of this table but the first.**

| exit | verdict or reason | what it means |
|---|---|---|
| 0 | `commit`, `merge` | shown by taking it out, in two sessions. `DRAFT.md` holds a text for you to check and rewrite |
| 1 | `candidate` | one commit is left, but it was not shown to be the cause |
| 1 | `parts` | no one commit holds half of the drop |
| 1 | `narrowed`, `undecided` | several commits are left, or the numbers do not decide |
| 1 | `stopped: not decided yet` | nothing was billed or built: say `--go`, or name the `changes.json` that calls the change |
| 8 | `not-reproduced`, `run-state`, `own-build` | the newer version is not slower: the drop is gone, or came from the caches or from how the build was made |
| 2 | (a reason) or `stopped` | something is missing on the command line, for example the build machine |
| 3 to 7 | `stopped` | a limit, a failed build, or a phone that no longer shows the drop; the line says which |

`results/raw/<campaign>/BISECT.md` has every step with every launch, what was ruled out and what is still open.
How it decides, and all options: [engine-bisect-v1.md](engine-bisect-v1.md).
