# From a lower number to the commits behind it

The week's page or its short text says that a number got worse on a phone, for example "LiteRT-LM, Qwen 3 1.7B, Galaxy
S26, CPU, a long text: prompt speed 21 % lower". This is the way from there to the same drop on a phone of your own, to
the commits between the two versions, and to where the time or the memory went. The page has each command ready to
paste, with the names of your row in it.

It works for LiteRT-LM on Android phones. For llama.cpp there are steps 3 and 5 (step 5 on the CPU only). A Mac, an
iPhone and a Windows laptop have no such way yet: the page shows the command and the list of each run.

You need Python 3 and a clone of this repository. With the page in front of you, start at step 3: its commands run in the
short clone of the README. Steps 1 and 2 read every record (about 1 GB): `git sparse-checkout disable` gets them.

**1. What got worse, and is it certain?**

```bash
./bench digest --print
```

It takes a minute or two. "Not confirmed side by side yet" and "not decided yet" mean that the two versions ran on
different days: the day or the phone may be the reason, and step 3 finds out. Under the text stand the commands for one
of the changes.

**2. Since when? And the commands for every other change:**

```bash
./bench page
```

Open `.dashboard/history/index.html`. "What changed in the last run" has a line for each change, and under each one for
the worse on an Android phone "Look into it" with its commands. The link in the line leads to all measurements of that
row, with their days and versions.

**3. Is it so on your phone?** Any Android phone on a USB cable, with `adb` on your PATH:

```bash
./bench versions v0.19.0 v0.21.0 --model litert-community/Qwen3-1.7B/Qwen3_1.7B.litertlm --backend cpu
```

About 25 minutes of phone time. It gets both programs and the model file, launches the two versions in turns, and ends with a verdict for the prompt
speed, the reply speed and the memory. It measures 1,024 tokens in and 256 out, also where the row on the page is
another test. With `--dry-run` it says what it would do, without a phone.

**4. Which commits lie between the two versions?** Nothing is measured.

```bash
./bench bisect matrices/dashboard-text-v1-android-qwen17.cells:12 --good v0.19.0 --bad v0.21.0 --metric prefill --route adb:s26 --dry-run
```

```text
1. Which libraries does each version compile? v0.19.0 (771b06e1a), v0.21.0 (a38b9962f)
  ruled out: pthreadpool (v0.19.0 and v0.21.0 compile the same commit 15a6644ba)
  moved: litert dcb657e8a -> e12b78b3e, org_tensorflow 4f8e6d470 -> 2b1a2b687, ml_drift 1b18771f4 -> 22c0ba797, XNNPACK 28d1fc6d9 -> 3d9b1d600, ...
```

The first line has LiteRT-LM's own commits, the last one those of each library. The search for the one commit behind a
lower speed takes a Galaxy S26, a Pixel 8a, a Pixel 11 Pro or a cloud phone, and a Linux machine that builds:
[engine-bisect-guide.md](engine-bisect-guide.md). For memory there is no search.

**5. Where did the time or the memory go?**

```bash
./bench profile results/raw/<run>/app-path-android/<record>.json --beside v0.19.0 --controls 2
./bench memory results/raw/<run>/app-path-android/<record>.json
```

`profile` needs a phone of the same model as the row's, on a USB cable. It names the programs that are missing, with the
line that gets each, and writes one HTML page: both versions, prompt and reply apart, by operation and by function
([profiling-subcommand-design.md](profiling-subcommand-design.md)). `memory` only reads the stored run: did the load,
the prompt or the reply take it ([memory-of-one-run.md](memory-of-one-run.md))?

As of 2026-12-23, steps 1, 2 and 4 and `./bench memory` ran as they stand here. Step 3 ran with a made-up phone to its
end, not on a real one yet. Step 5's `profile` has run on CPU rows on a lab phone, not on a phone on a cable.
