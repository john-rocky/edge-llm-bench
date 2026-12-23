# Which change made it slower? A one-page guide to `./bench bisect`

You have two LiteRT-LM versions and one row (model, prompt, CPU or GPU) that is slower on the newer one. `./bench
bisect` launches builds in turns on one Android phone and searches for the commit behind the drop. It names a commit only
when the slow version **without that commit** is fast again, in two separate sessions. Otherwise it says what it could not
show. It writes files for you to read and sends nothing.

**Do not use it** for a drop you saw once in numbers of different days: run step 2 below first, it may be gone. It does
not search other engines, iPhones or Macs. For an answer that changed instead of a speed, see the second half of the
[reference](engine-bisect-v1.md).

As of 2026-12-23 it was checked with made-up phones only: no session on a real phone, and no finished search build.

## What you need

| for | you need |
|---|---|
| the plan | this repository and python3; two clones, below |
| a session | a cloud phone, billed to your project: steps 1 and 2 of [ddp-phone.md](ddp-phone.md). An attached phone (`--route adb:<key>`) also needs a phone-lock program of your own, named under `hold_cli` in `ops/dashboard-v1/schedule.json` |
| the search for a commit | a Linux machine you reach by ssh, with git, git-lfs, bazelisk, python3 and an Android NDK |

```bash
git clone --filter=blob:none --no-checkout https://github.com/google-ai-edge/LiteRT-LM ~/src/LiteRT-LM
git clone --filter=blob:none --no-checkout https://github.com/google/XNNPACK ~/src/XNNPACK
```

## Three steps

**1. The plan.** Nothing is measured, built or billed. `:74` is the line of the row in the cells file; `--metric` is
`prefill` (prompt speed) or `decode` (reply speed).

```bash
./bench bisect matrices/dashboard-text-v1.cells:74 --good v0.18.0 --bad v0.19.0 --metric decode \
    --route ddp:m1q-36 --src "$HOME/src/LiteRT-LM" --clone XNNPACK="$HOME/src/XNNPACK" \
    --campaign my-search --dry-run
```

It prints the minutes of the first session, the libraries that changed between the two versions, and how many sessions,
phone minutes and builds the whole search may take. That can be more than a day of phone time: read it before you go on.

**2. One session: does the drop come back?** The same command with `--max-sessions 1` in place of `--dry-run`. The answer is the
line under question 1. Exit 8: there is no drop, you are done. Exit 5: the last line names the next question. If that is the
first question again, one session was not enough: `--max-sessions 2`. If it is another one, the drop is there: go on with step 3.
With any other exit the last line says what the next step needs.

**3. The search.** The same command again with higher limits and your build machine. It reads the first session from disk
and goes on from there. After a break, start the same command again. Keep `--campaign`: without it the name holds the date,
and the next day a new search would start.

```bash
    ... --campaign my-search --max-sessions 25 --max-builds 20 \
    --build-host <ssh name> --build-work <folder there> --build-ndk <NDK folder there>
```

## An example, with made-up numbers

The self-test's made-up phone. Versions, speeds and commits do not exist. v1.3.0 replies more slowly than v1.0.0; the search
took 10 sessions and 10 builds. This is what it printed, shortened:

```text
1. Does the drop come back in turns on one device?
  v1.3.0 against v1.0.0: -18.1 % (margin 5.7)
  ruled out: our own build (both made with NDK of the same compiler, clang 20.0.0)
4. Between which releases?
  in turns: v1.0.0, v1.1.0, v1.2.0
  fast to middle +0.4 % (margin 3.5), middle to slow -15.9 % (3.5): the speed changes between the middle and the slow build
5. Is it XNNPACK or the rest of the tree? The slow tree with the fast one's XNNPACK
  ruled out: XNNPACK (putting the other version's in place does not move the speed)
litert_lm: 14 commits between the two
10. v1.3.0 without litert_lm 7d5b40bbc: is the speed back?
  fast to middle -0.9 % (margin 3.7), middle to slow -14.9 % (3.7): the speed changes between the middle and the slow build
11. v1.3.0 without litert_lm 7d5b40bbc: is the speed back once more?
  fast to middle -0.2 % (margin 3.6), middle to slow -15.0 % (3.6): the speed changes between the middle and the slow build
commit: litert_lm 7d5b40bbc9d2698ed30f49015dc5b17e781b5fda (2026-12-23, Engine change 21)
```

How to read it: each step launches a fast, a middle and a slow build in turns, and the drop sits on one side of the middle
one. In steps 10 and 11 the middle build is v1.3.0 without the commit. It is as fast as v1.0.0 (-0.9 % and -0.2 %, inside
the margin), and v1.3.0 is slower than it by 15 %. That is the proof, twice.

## When it is not proven

Here the search ended at the same commit, but taking it out did not help:

```text
10. v1.3.0 without litert_lm 7d5b40bbc: is the speed back?
  fast to middle -16.7 % (margin 3.7), middle to slow +1.3 % (3.7): the speed changes between the fast and the middle build
candidate: the search ended at litert_lm 7d5b40bbc9d2698ed30f49015dc5b17e781b5fda (2026-12-23, Engine change 21), but v1.3.0
with it taken out is as slow as before: it is not the cause, or something later is slow as well. It is not named
```

**Do not report a commit from any line of this table but the first.**

| exit | last line starts with | what it means |
|---|---|---|
| 0 | `commit`, `merge` | shown by taking it out, in two sessions. `DRAFT.md` holds a text for you to check and rewrite |
| 1 | `candidate` | one commit is left, but it was not shown to be the cause |
| 1 | `parts` | no one commit holds half of the drop |
| 1 | `narrowed`, `undecided` | several commits are left, or the numbers do not decide |
| 8 | `not-reproduced`, `run-state`, `own-build` | the newer version is not slower: the drop is gone, or came from the caches or from how the build was made |
| 3 to 7 | `stopped` | a limit, a failed build, or a phone that no longer shows the drop; the line says which |

`results/raw/<campaign>/BISECT.md` has every step with every launch, what was ruled out and what is still open.
How it decides, and all options: [engine-bisect-v1.md](engine-bisect-v1.md).
