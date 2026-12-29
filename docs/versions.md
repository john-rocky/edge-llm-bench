# Two versions of an engine side by side on your own phone

`./bench versions` runs one model on an older and a newer version of LiteRT-LM or llama.cpp, in turns, on an Android phone on your desk, and says what changed.

**You need** a Mac or Linux computer with Python 3.9 or newer, Git and [`adb`](https://developer.android.com/tools/releases/platform-tools), and an arm64 Android phone on a USB cable. On the phone, switch on Developer options (tap the build number seven times in About phone) and USB debugging in them, and allow the computer when asked.

## Run it

```bash
git clone --depth 1 --filter=blob:none --sparse https://github.com/john-rocky/edge-llm-bench
cd edge-llm-bench
git sparse-checkout set --no-cone '/*' '!/results/raw/'
python3 -m venv ~/elb-venv && . ~/elb-venv/bin/activate && pip install huggingface_hub
./bench versions v0.20.2 v0.21.0 --model qwen3-0.6b --dry-run
./bench versions v0.20.2 v0.21.0 --model qwen3-0.6b
```

The `--dry-run` line needs no phone: it names the downloads (here about 420 MB) and the time on the phone by its own estimate (here about 13 minutes, or 43 for `b13132 b13368` on the CPU). Then leave the phone alone on the cable.

- Older version first. A LiteRT-LM build of your own can stand in place of the newer one: a folder with `litert_lm_advanced_main` and the `.so` files it loads, or a `.tar.gz` of them, here or at an https address.
- `--model` takes a name from `./bench compare --list`, `ORG/REPO/FILE` on the Hugging Face Hub, or a file on your computer.
- With several phones, add `--device SERIAL`.

Each version is launched 5 times, in turns, 60 s apart: 1,024 tokens in, 256 out, after a warm-up. LiteRT-LM runs on the GPU and llama.cpp on the CPU, unless `--backend` says otherwise.

## What comes out

For each of prompt speed, reply speed and memory: the middle of each version's runs, the lowest, the highest and the verdict. **An example with made-up numbers** (the command has not been run on a real phone yet):

```
Prompt speed, tokens per second: v0.20.2 2,100 (2,090 to 2,104, 5 runs), v0.21.0 2,110 (2,099 to 2,118, 5 runs): no change of more than 5 %, one night so far.
Reply speed, tokens per second: v0.20.2 52.0 (51.7 to 52.1, 5 runs), v0.21.0 47.8 (47.6 to 48.0, 5 runs): 8 % slower, one night so far.
Memory, MB: v0.20.2 625 (625 to 625, 5 runs), v0.21.0 625 (625 to 625, 5 runs): no change of more than 5 %, one night so far.

What to do now: to confirm it on a second night, the same command again after 02:25 on 24 December.
```

The last line names the folder with every record and a page. `-pregpu` after a version (the build with Google's GPU library) and a warning about `HF_TOKEN` are normal.

A speed is called faster or slower when each version has 3 runs or more that count, the runs of the two do not overlap, and the difference is more than 5 % and more than such a phone moves by itself. For a much larger change 2 runs of each version are enough. On two nights, more than 3 % on both, the same way, is enough. If the learned limit for swings within one version exceeds 8 %, both nights must pass the limit for that direction. On the CPU, where llama.cpp runs, plan for two nights: on most phones one night cannot call a change of the reply speed there.

## When it is not decided

| It says | Do |
|---|---|
| `no change of more than 5 %` | stop. Where it adds `every run is lower` (or higher), a second night can still call it: follow `What to do now` |
| `not decided yet` | these runs cannot settle it: follow `What to do now`, as a rule the same command after the time it gives. The new runs are added, and both nights count |
| `cannot tell` | too few runs counted: the same command again |
| `What to do now: nothing more` | stop: this phone cannot tell the two apart |

The next day, in a new terminal, `cd edge-llm-bench` first; if it then asks for `huggingface_hub`, type `. ~/elb-venv/bin/activate`.

## When it does not work

The message says what to do. The usual ones: **no phone** or `unauthorized` (cable, USB debugging, allow the computer), **too warm** (out of its case, off a charger pad, let it cool), **no published Android build** of a version (it names those that exist). If the cable comes loose or you press Ctrl-C, what was measured is kept, but the same command starts from the first launch again. For iPhones and Macs this command does not work.
