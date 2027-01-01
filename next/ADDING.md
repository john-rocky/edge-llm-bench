# Measure your own model, file or runtime

Start in the top folder of [a clone](../README.md#compare-one-model-on-your-own-machine) with Python 3.9 or newer. On Windows, use PowerShell and type `py -3` or `python` for `python3`, in printed commands too. LiteRT-LM and MLX come as Python
packages that ask for 3.11 or newer: the runner takes one that is installed beside yours.
An id is the short name you type, a label the name in the table. Your entries go in `mine/lists`, one JSON object a line. `# network` marks a command that downloads. In zsh, the shell of a Mac, run `setopt interactivecomments` before you paste one.

## One model from the Hub

Try Qwen3 0.6B with llama.cpp on the CPU. The first run downloads the program and weights. Allow space in `~/.cache/edge-llm-bench`, or set `BENCH_CACHE`. A download leaves 5 GB of the disk free, or as many as `BENCH_KEEP_FREE` says. `run.py` says how much it will fetch, `python3 next/fetch.py list` what the cache holds.
`python3 next/fetch.py clean --keep-gb 50` deletes the oldest downloads until 50 GB are left, and `--dry-run` shows which. `python3 next/phone.py clean --keep-gb 20` does the same on a phone. Old programs stay in the cache: delete those by hand.
```sh
python3 next/add.py model Qwen/Qwen3-0.6B --only gguf # network
python3 next/add.py task chat --prompt prompts/text/short-chat.txt --tokens 128
python3 next/run.py --model qwen3-0.6b --runtime llama.cpp --processor cpu --task chat # network
python3 next/make.py --records mine/results --out mine/page
```

Open `mine/page/index.html` to see the table. The first command adds the model and one GGUF file per width unless listed, and shows alternatives. With `--only onnx` it takes the first folder per width and distinct set of providers. A program uses the first compatible choice at that width unless `first_on` gives a preference. Give `add.py file` the folder containing `genai_config.json` and its decoder.
For a model already listed, `python3 next/add.py nights MODEL_ID [--shared] [--dry-run]` adds missing nightly rules without the Hub.
Use `--all` to see every file. To take one, copy the command under its number. One that is listed shows its id instead. Measure either with `--file` and the id.
Programs that can read the question afresh answer five times on a computer or twice on a phone. Others answer once. Set `--replies 1`
for one answer from every program. With several answers each start gives the median speed of its counted
later replies. The speed shown is the median over the starts, followed by the first reply's speed. Only the first four replies of a start can count.
If the CPU is much slower than expected or one reply takes many times as long as the next, try `python3 next/run.py --fact threads=N` with a different thread count and the other options as before.
llama.cpp reserves context in steps of 256 tokens (672 asked, 768 reported).

## Two files of your own

Put two GGUF copies of one model here, one at 4 bits and one at 8. Use your own names in place of these. If you skipped the first example, run its `add.py task chat` line first.

```sh
python3 next/add.py model example-2b --label "Example 2B"
python3 next/add.py file small.gguf --model example-2b --id small
python3 next/add.py file wide.gguf --model example-2b --id wide
python3 next/add.py list files --mine
python3 next/run.py --model example-2b --runtime llama.cpp --processor cpu --task chat --launches 3 --dry-run
python3 next/run.py --model example-2b --runtime llama.cpp --processor cpu --task chat # network
python3 next/make.py --records mine/results --out mine/page
```

Each `file` command prints its entry. Look there for `facts.bits` and a `sha256:` mark. A model added by `file` starts with its id as the label.
Give another `--id` for a second entry. Without one, the command updates the entry with the same path, or else the one with the same content, if the companions are the same.
`--first` puts it before your other files of that model and kind. A thinking hint tells how to record the template default without changing it.
Use `--file wide` for one file, `--fact bits=8` for one width or `--all-files` for all eligible copies.
The first available copy wins per kind, width and draft choice. Known widths take priority.
By default, the runner skips files marked `--made-for "*/gpu"` on a CPU. The 100 GB download limit covers models, companions
and programs. Set it with `--download GB`. Use `--download inf` for files of unknown size. Package installs are not counted, but they need an allowance above 0.

## Ask your own question

The commands from here on use the names made above. Save plain UTF-8 text in `question.txt`. A path outside the project works too.
Keep the file for new runs. Look for “My question” in the table.

```sh
python3 next/add.py task question --label "My question" --prompt question.txt --tokens 32
python3 next/run.py --file wide --runtime llama.cpp --processor cpu --task question # network
python3 next/make.py --records mine/results --out mine/page
```

## Name a condition and its column

A fact says how you ran the model. Suppose a program offers an 8-bit cache.
Call that value `8bit`. Use the same name only for the same condition.
The following commands give it words and name one combination to compare.

```sh
python3 next/add.py fact cache --usual usual --words "cache {value}"
python3 next/add.py column "8 bit, first reply, cache 8bit" --fact bits=8 --fact reply=first --fact cache=8bit
python3 next/make.py --records mine/results --out mine/page
```

Earlier results that do not tell the fact count as `--usual`, so they stay comparable.
Leave usual values such as the usual context and no draft out of a column. Threads are a
choice beside the result. Use `--beside` instead of `--usual` for facts like that.
An unlisted column shows speeds without comparing them. The page folds it under “more lines” below the table. When you name it,
the command prints any old column ids that now have a name. Rebuild the table
to include earlier results. The engine needs words for the fact too.

## Teach the runner your engine

Suppose your program takes a GGUF path after `-m`, a question file after `-f`
and a reply length after `-n`. It also knows `--threads`, `--gpu` and `--cache`. It prints the reply on standard output.
On standard error it says `on CPU` or `on GPU` and prints lines like `prompt eval time =
10 ms / 20 tokens (2000 tokens per second)` and `reply eval time = 80 ms / 32 tokens (400 tokens per second)`.

Save this as `engine.json`. Replace the platform and full program path,
then adapt the words and patterns to what your program actually prints.

```json
{
  "id": "example-engine", "label": "Example engine", "kinds": ["gguf"],
  "programs": {"linux-x64": {"program": "/opt/example-engine"}},
  "run": ["{program}", "-m", "{file}", "-f", "{prompt_file}",
          "-n", "{tokens}", "--threads", "{threads}"],
  "processors": {
    "cpu": {"add": [], "proof": "on CPU"},
    "gpu": {"add": ["--gpu"], "proof": "on GPU"}
  },
  "settings": {"cache": ["--cache", "{value}"]},
  "reads": {
    "reply": "stdout",
    "prompt_tokens": "prompt eval time .* / ([0-9]+) tokens",
    "reply_tokens": "reply eval time .* / ([0-9]+) tokens",
    "prefill_tps": "prompt eval time .*[(]([0-9.]+) tokens",
    "decode_tps": "reply eval time .*[(]([0-9.]+) tokens"
  }
}
```

Platforms include `linux-x64`, `linux-arm64`, `mac-arm64`, `mac-x64`,
`windows-x64`, `windows-arm64` and `android-arm64`.
Each word in `run` can use `{program}`, `{folder}`, `{file}`, `{tokens}`, `{threads}`, `{release}`, `{draft}` or `{tokenizer}`.
Use `{prompt_file}` or `{prompt}` for the question, `{chat_file}` or `{chat}` for [the model's form](lists/README.md#models-and-files).
`{python}` runs the runner's Python. `{programs}` locates `next/programs` or its phone copy.
For several answers see [the replies entry](lists/README.md#runtimes).

Choose processor names freely. A missing match for `proof` breaks the launch
so a silent fallback cannot win. Choose words that no reply would hold. Without a proof rule you get a note.
The runner searches both streams for each regular expression. The last match wins. Put one pair of capturing
parentheses around the number, and in `reply` around the answer alone. Match an echo of the question with `{prompt}`
or the whole formatted text with `{chat}`, as in `"reply": "\\A{chat}(.*?)\\r?\\nPyTorchObserver "`.
Besides the five names above, `reads` can give `ttft_ms` (time to first token),
`total_ms`, `context_tokens` (space reserved), `memory_mb` or other measures.
Use `{"json":"timings.first_ms"}` for a JSON field (`answers.0.text` = the first of a list) or
`{"find":"first ([0-9.]+) s","times":1000}` to convert seconds. If a program's own two speeds do not part at the
first token of the reply, it needs [a rule more](lists/README.md#the-first-token).

Map a setting to words in `settings` and give its [defaults](lists/README.md#launch-defaults) on the runtime or machine.
Here `8bit` fills `{value}`. For a switch use `"thinking":{"on":["--think"],"off":["--no-think"]}`,
for a program with a separate word for each value `"kv_cache":{"q8_0":["--tidy"],"f16":[]}`.
Empty brackets add no words. An unsupported value gives a message like
`example-engine does not support kv_cache=q4_0. Supported values are q8_0, f16`.

```sh
python3 next/add.py runtime engine.json
python3 next/run.py --try example-engine --file wide --task question
python3 next/run.py --runtime example-engine --processor cpu --file wide --task question --fact cache=8bit --dry-run
python3 next/run.py --runtime example-engine --processor cpu --file wide --task question --fact cache=8bit
```

The trial asks once, for at most 16 tokens, and saves no result. Check the command, exit code and source of each reading.

## Name this computer

```sh
python3 next/add.py machine desk --label "My desk" --threads 2 --launches 1
python3 next/run.py --machine desk --runtime example-engine --processor cpu --file small --task question
python3 next/make.py --records mine/results --out mine/page
```

Add `--replies 3` to the machine command for three replies per launch from each engine with [a replies entry](lists/README.md#runtimes). The run command can override it.
Use `--also` with the name detected by the runner to match this computer without `--machine`.

## Undo, fix a mistake or finish a stopped run

```sh
python3 next/add.py list machines --mine
python3 next/add.py remove machines desk
```

`remove` takes out the entry and keeps your results.
To correct a typo, edit the line that the message names. Remove a faulty line by `--line`
and its number. To change an engine, edit its entry or remove it and import it again.
For an unreadable file, fix the path or access. Then run the printed command, or your own again if only `--help` is printed. Exit 3 means a partial result.

`python3 next/add.py check` reports errors and lists up to ten files per missing fact that prevents comparison. To see all files, run
`python3 next/add.py list files`. Use `line` to add an entry to any list in `next/lists/README.md`, even an empty list. In PowerShell, write `\"` for each quote inside it.
`python3 next/add.py line releases '{"runtime":"example-engine","release":"a1b2c3","label":"2.1"}'`

The runner waits up to five minutes for heat or other work and up to twenty for a phone CPU clock. `--wait 0` skips both waits.
Set `--limit` for a slow launch and `--rest` between launches, both in seconds.
After Ctrl-C copy the printed `--again` command with its results folder.
It starts a new set beside the old one and repeats unfinished groups in full,
including good launches in those groups. `--plan` takes the plan JSON file
and runs the whole plan again, with its wait and limit unless you give others.

## Read a record

In each set under `mine/results`, open `0001.json` beside its two output files.

| Field | Meaning |
| --- | --- |
| `asked_processor`, `processor` | Request and result. Without proof the request stands. Failed proof leaves the result null. |
| `context`, `conditions.context` | Tokens reserved as set or reported, else null. The condition can be `usual` even when the size is unknown. |
| `how` | `timed` for a direct reading, `outside` for a substitute such as speed from reply count and elapsed time, `estimate` with its `low` and `high`. |
| `start_to_reply_ms`, `start_to_end_ms` | Time from start to the first reply's first letter, and for a single reply, to exit. Both include loading. |
| `release`, `release_day` | Version and publication day. For a local path the version can be null and the date comes from the program file. |
| `asked_replies`, `passes` | How many replies were requested and what each gave. A pass with `wanted` false shows whether speed keeps rising. |
| `counts`, `broken`, `notes` | Whether a pass counts, the reason for failure, and cautions. A note alone does not break a pass. |
| `program_mark` | Digest of the program and libraries beside it, or of the installed packages. |
