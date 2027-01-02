# Bench lists

Use one UTF-8 JSON object per line. Blank lines and lines starting with `#` are fine.
Order is display order, and the page sets the first runtime beside each other one. Run `python3 next/read_lists.py check` to see which lines need attention.

Put personal entries in `mine/lists` at the repository root or set `BENCH_MINE` to another folder.
Standards keep their history as described below. Otherwise the same key replaces a whole entry in place, except in `packages.jsonl`, where the first set and pip version for a release are permanent. Use `{"id":"example-engine","out":true}` to hide an ordinary entry.
For a key with several fields, include them all. The table in `read_lists.py` gives the fields in key order.

A missing list has no key in the result of `read()`. A bad field leaves out the whole entry, or only itself where the entry can stand without it, and
puts a message in `.faults`. Invalid JSON, a value outside an object, a repeated key or a second line
for the same mark in a shared list with different models or matching facts and companions, or a column with an unknown fact raises `BrokenList` with all the locations.
A broken line in the personal `packages.jsonl` is an exception. `read()` records it in
`.faults` and `.bad_packages` and continues so other programs can still run.
A field without a meaning here is kept and named once in `.notes`. For repairs, `read(broken="keep")`
includes these errors in `.faults` and keeps the first entry for a repeated key.
`add_line` and `remove_line` can edit a good entry while another line is broken.

For Python programs with several packages, `week`, `fetch` and `run` save missing sets in the personal `packages.jsonl` once it is 00:00 UTC on the third day after the engine's first upload date, using the highest final companion versions uploaded by then.
Before each offline page build, run `python3 -B next/releases.py packages mlx --into next/lists/packages.jsonl` with network access to fill gaps among the ten newest releases, then rebuild to include records that lacked a line.

Run `python3 -B next/releases.py packages mlx-swift --into next/lists/packages.jsonl` to save Swift sets.
The first package in `built_from.packages` is the engine. A wait can become a pair of commits or a decision to pass over an engine.
Where several Macs share their records, one of them settles the exact packages of a new set: set `BENCH_SWIFT_RESOLVE=1` on it for the first fetch, and share its
`mine/lists/packages.jsonl` with the records. The other Macs use the newest set with a saved `Package.resolved`.
Builds must keep every pin's identity, location, revision and version.

For a runner between tags, `built_from.pinned` takes the reviewed checkouts in
`packages.jsonl` in descending commit-day order. See [Core AI](../programs/coreai/README.md).
With `system_release`, the page combines a new record's release with its system version and build.
The release to ask for on the command line is still the runner's.

## Models and files

`{"id":"qwen3-0.6b","label":"Qwen3-0.6B","base":"Qwen/Qwen3-0.6B"}`

`{"id":"example-file","model":"qwen3-0.6b","kind":"gguf","from":"./model.gguf"}`

A model has a display label and may give its original repository in `base`.
`also` lists names used by older records. With `lists = read_lists.read()`, call `lists.model_of(name)` to look up a repository, an alias or a path within that repository.

For a program that needs a formatted question, use `{chat_file}` for a UTF-8 file or `{chat}` for its text.
Give the model a `chat` field such as `"chat":"User\n{prompt}\nAssistant\n"`.
Each text must contain `{prompt}` exactly once. For a model with a thinking switch, give an object
with `plain`, `thinking` or both. A single text takes no thinking setting.

A model is told nothing about thinking, unless its line says so: `"thinking":{"itself":true,"say":false}`.
`itself` = whether it thinks first when nobody says anything. `say` = what every runtime is told, or some of them by name:
`"say":{"llama.cpp":false}`. `add.py model example --label "Example 2B" --thinks on --say llama.cpp=off` writes it.
A runtime that has no words for it runs all the same, and its record says so. `--fact thinking=true` asks for it in one run,
and a runtime without words refuses that. A bare text gets the form of what the model is told, else of what it does by itself.
If the requested form is missing, the runner skips that combination before fetching or starting it.
Use `{prompt_file}` or `{prompt}` to send the original question, including when it already contains turn markers.

Run `python3 next/tools/chat_forms.py qwen3-0.6b` to write the form from the repository in `base` into the shared `models.jsonl`, and `itself` where nobody has yet.
Only this tool needs `jinja2`. Add `--check` to compare without writing, or `--from FOLDER` to read
`tokenizer_config.json` and any `chat_template.jinja` locally. For several models use a subfolder per
repository, such as `Qwen_Qwen3-0.6B`. The plan keeps the forms for later launches.
The record keeps the original `prompt_mark` and adds `way.chat_mark` for the text sent in chat form.

Each file belongs to one model, and `lists.model_of("ORG/REPO")` gives the model of a repository or of an older name. A runtime must read the file's `kind` and may also need a file made for its processor or program.
If the runtime gives a `file_names` regular expression, the whole file name in `from`, without the folders, must match it.
This also applies to `--file` and `--all-files`. For ExecuTorch put `-mlx-` in the name of your own GPU `.pte` file and leave it out for the CPU (a Qwen name with both `-mlx-` and `-xnnpack-` goes to both).
The model selects the CPU program for Qwen and Gemma 4. For a model of your own, put `gemma-4` or `gemma4` in the file name to use the Gemma runner.
Gemma requires a CPU export. Give its `tokenizer.json` in `with.tokenizer`.
The Gemma runner formats the question. Qwen reads a formatted prompt file.
The order is the order of preference: a run without `--file` takes the first file of each kind and width.
`add.py file ... --first` puts one before the others of its model and kind. Shared files stay before your own: name yours with `--file`.
Where another file goes first on some machines only, its line names them: `"first_on":[{"machine":"kind:Mac","processor":"gpu"}]`.
Either may be left out, and `machine` may be an id. Every file that names the place is measured there, and none of the others of its
kind and width. `add.py file ... --first-on kind:Mac/gpu` writes it, `next/tools/first_on.py` for all the tracked models at once.
A new file that may be faster is measured in turns with the file that goes first: `"beside_on":[{"machine":"kind:Mac","processor":"gpu"}]` in its line,
or `add.py file ... --beside-on kind:Mac/gpu`. It is for the files of every runtime alike and takes no place from another file. When both have numbers of
one sitting, `python3 next/tools/settle.py PAGE` (the folder of a built page) gives the faster one the place and takes `beside_on` out of the line.
It has to be ahead by the width of a row in `widths.jsonl` and behind on none; ahead on one row and behind on another, or answers that are not checked, leave both lines as they are.
`python3 next/tools/beside_on.py FILE_ID` writes it at the places that the file is made for, with `--before` also for a file that no longer goes first.
That list tracks Macs, iPhones and Android phones. Linux and Windows take the file that all of these take on the same processor.
Where the page of a file names it for some places only, its line says so in the same form: `"made_for":[{"processor":"gpu"}]`, or
`add.py file ... --made-for "*/gpu"`. A run without `--file` or `--all-files` does not take it on another processor there, and a number that was measured
so says `ran with the file made for the GPU`.
In `made_for` and `first_on`, a place may also name a `runtime`, one program id or a list of ids. Omit it for all programs.
A choice naming both a particular machine and a program leaves the usual file order elsewhere alone.
Only a matching `first_on` that names the program can override `made_for` in a default run.
Give a local path, HTTPS URL or `hf:ORG/REPO/PATH` in `from`. End a folder with `/`.
Use `with` for additional sources by role, such as a tokenizer.
Give a file that can only help another model, such as a separate prediction head, `"helper":true`.
The runner can use it in `with` and skips it when choosing the model itself.

Use `sha256:` and the full digest as the file's `mark`. For several files use
`scripts/model_bits.py`'s `content_key` on a map of relative paths to full SHA-256 digests.
A single member gives its own digest. For several, sort by path, put one space between
each path and digest, join the lines with a newline and hash the UTF-8 bytes.

Include all shards of a split GGUF.
For MLX use top-level `*.safetensors` and any files in `model_bits.MLX_SIDE_FILES`.
For Core AI include every file below the folder, with `/` between path components.
For ONNX include the named decoder, each external file it references and the tokenizer and configuration files in `fetch.GENAI_SIDE`.
Where only a Core AI graph was read, `"mark_of":"main.mlirb"` identifies its digest in `mark`.
The runner checks that graph and records the digest of the entire folder in the plan and result.
Older records name an ONNX folder by the digest of its `model.onnx`, which stands in `also`.
`bytes` counts the weights alone, without the JSON and text files beside them.

Without a digest use `rev:ORG/REPO@REVISION/PATH`. Omit `/PATH` only for a model at
the repository root. Without a revision use `name:ORG/REPO/PATH`.
Put other known marks in `also`. A primary mark takes priority over an alias.
The same file may stand twice, alone and with a companion in `with`. Its mark then leads to the first entry.
In your own list, `add.py file` creates or updates the given id, adding `+draft` for a draft companion. Without an id it matches path, then content, with the same companions.
The generated lists omit aliases shared by different contents. Where every content that stood under such a name was read
and all have the same width, a line of its own has the name as its `mark`.
`told_by` names the record or document that tells a width nobody read. Such a line has no `facts.bits`, so it is
compared with nothing unless its record gives a width, and `make_up` says what was told.

Record the mixture and bits per weight in `make_up`. For `facts.bits`, take the smallest
width holding at least 10% of the body weights. Write 1–4 as `"4"`, 5–8 as `"8"`,
and higher widths as their own number in quotes. Omit bits until the content is known.
If the file width is unknown but the record specifies one, the page uses that width and marks it as coming from the label.

## Runtimes

`{"id":"example-engine","label":"Example engine","kinds":["gguf"],"programs":{"linux-x64":{"program":"/opt/example-engine"}},"run":["{program}","{file}","{prompt_file}"],"reads":{"reply":"stdout","decode_tps":"([0-9.]+) tokens per second"}}`

Give a command and output patterns, or use `"runner":"matrix"` for an engine that `./bench matrix` measures. `next/run.py` cannot start that one.
A runtime may occupy one line of `runtimes.jsonl` or one JSON object in `runtimes/<id>.json`.
To put a separate file in display order, write just `{"id":"example-engine"}` in
`runtimes.jsonl` and give the full entry in `runtimes/example-engine.json`.
Files without an order line follow in name order.
For a downloaded program, `"beside":["mlx.metallib"]` requires a nonempty file next to the executable. The runner skips this check for your own executable.
Use `by_file` for programs in the same archive with the same settings and release order.
Give one rule or a list. The first matching `file_names` selects the `program` and can replace `run` and `reads`.
Its `replies` can name a program for several passes, the first release expected to include it (`from`, one tag or a tag per platform)
and the usual count (`default`). A night checks the archive before saving the count.
The page uses the single-pass program name for both. The command and digest identify the executable that ran.
With `"optional":true` a run takes only final releases already installed here, unless you name the program with `--runtime` or `--try`.
After a night that measured something and built its page, the computer looks once for a final release of each optional
program in its rules, if a few minutes are left. It installs a complete one for the next night.
For a shared runtime, name the program in its standard, for example `"runtime":"executorch","program":"executorch-mlx"`, or give `"processor":"gpu"` where that identifies the program.
`also` maps the names that older records use for this runtime to the processor they stand for.
`release_texts` takes a text apart that holds a release and a build, as older records write it: the first line whose `names`
fits the whole text gives the release (its one group) and the build. `read_lists.release_of` asks it, for every reader.
`add_line` uses a separate file for entries longer than 300 characters in compact JSON.

A release can hold several programs. `"build":"cpu"` names the platform's own, and `builds` holds the others with what differs:

`"builds":{"cuda":{"archive":["example-{release}-cuda.zip","cuda-libraries.zip"],"processors":{"gpu":["--gpu"]}}}`

The first archive holds the program, the files of the others are put beside it. Unless a default selects one build, the runner measures every build
that names the processor. Use `--fact build=cuda` to take one. The record has the name in `settings`.

`"processors":{"gpu":{"add":["--gpu"],"prepare":true}}` is for a program whose first start with a file builds something
that later starts find. The runner then starts it once for each file, asking for one reply of one token before it measures.

`"cannot_load":"Model type \\S+ not supported"` holds the words with which a program refuses a model that it does not know. When it ends with them on stderr,
before any reply, the run leaves out its other launches of this file with this release. A night that the lists planned then leaves the file out until the program's next
release, or until 70% of the days of its rule have passed, and its log names the file each time. The words belong in the line only after a real start showed them.

### The first token

`prefill_tps` counts the question up to the first token of the reply, and `decode_tps` the tokens after that one over their own time.
ExecuTorch on Mac and Android divides all Gemma 4 reply tokens, including the first, by the generation time.
`"reply_tokens":{"find":"([0-9]+) steps","plus":1}` is for a program that does not count the
first token. Of a list of rules the first that finds something counts.

Some engines read the end of the question in the first step of the reply and stop the question's clock before that step.
Their own two speeds then show the question too fast and the reply too slow beside other engines. For such a program give the
two speeds and the two counts as it prints them, and in `reads` add

`"first_token":{"first":"first token after ([0-9.]+) s","ended":"reply ended after ([0-9.]+) s"}`

Both are seconds from the question. The runner works out `prefill_tps`, `ttft_ms` and `decode_tps` from them. In a log whose clock
starts earlier add `began` and `asked`, each with the time of its line: `first` then counts from `began`, and `ended` is the time of its
line too. `again` finds what the engine reads once more behind the reply, with two groups for tokens and tokens per second.
Where the clocks are missing, the three numbers are estimates and keep the ends that are sure.

On a pass, `total_ms` has `made: true` only when the time was added up from parts, and `how` still describes the clocks of those parts.
The table gives `values.total_ms` the same mark if any pass used for its median has it.
On a pass with `ran_on: true` the engine wrote on after the last token that was asked for, so nobody knows when that reply would have come back.
A number with such a pass has no `total_ms`, and the table says why in its place.

A program that can answer the same question several times in one start can declare `replies`.
Put it in the runtime, platform or build entry. An example is

`"replies":{"add":["--replies","{value}"],"each":"^<<< reply [0-9]+ >>>$","anew":"Each question starts a new conversation."}`

These three fields are required. For more than one reply the runner adds the words in `add`,
replacing `{value}` with the count. The optional `only`, for example `["rest"]`, names settings that the program refuses
without a second reply. A launch of one reply is planned and recorded without them. Print a line matching `each` before each answer on standard output.
Print the same lines on standard error if it carries readings for individual replies.
A program may also run its replies together on standard output and tell them apart only among its messages.
Then `each` is the message that begins a reply, and `reads.reply` finds the text in that part of the messages.
The runner applies `reads` separately to each part. Include `reply_tokens` for every answer.
Processor proof and reserved context apply to the whole launch. In `anew` say how the program
keeps earlier questions from helping the next one. This sentence goes in `way.replies`.

In `reads`, use `"outside":{"json":"outside"}` to save the wrapper’s timings for each pass.
`first_text_ms`, `last_text_ms` and `end_ms` measure milliseconds from sending the question to the first text, last text and end of the stream, respectively.
`texts` counts all chunks from the first through the last chunk containing text, including any empty chunks between them.

Use `["{python}","{programs}/ask.py","{program}"]` for a script in `next/programs`, or
`["{program}","{programs}/ask.py"]` for a package's own Python. On a phone `{programs}`
points to the folder copied there. The record names the script and keeps the engine's digest.
Keep switches such as `"thinking":["--thinking","{value}"]` in `settings`.

### ExecuTorch

Use `--runtime executorch --processor cpu` with an XNNPACK export and its tokenizer.
The Linux x86-64 program comes from `linux-executorch-TAG` in this repository.
The [release notes](https://github.com/john-rocky/edge-llm-bench/releases) give the minimum glibc version for each package.
The Linux trial runs Qwen3 0.6B on short-chat with six threads. The export sets the context size.
The Mac and Android programs come from `macos-executorch-TAG` and `android-executorch-TAG`.
Qwen normally runs the full prompt twice with `et_llama_passes` (Linux, or Mac and Android from v1.7.0).
Without it, `llama_main` runs once. A comparison then uses one reply from each release.

### ONNX Runtime GenAI

Use `--runtime onnxruntime-genai` for CPU. For GPU, append `-ep-webgpu` on Apple Silicon or Windows x64,
`-cuda` on Linux or Windows x64, or `-directml` on Windows x64. These programs share one
runtime in the table. Each keeps its own package versions. `"extras":{"onnxruntime-gpu":["cuda","cudnn"]}`
beside `python` adds the optional packages of one of them, here NVIDIA's libraries
(1.2 GB to download on Windows, 1.3 GB on Linux).

Use the folder with `genai_config.json` and the decoder named by `model.decoder.filename`. Resolve external data paths relative to that decoder.
The provider options tell which program the folder is for. Where they are empty, a name starting with `cpu` or `gpu` tells the processor.
CPU, CUDA and WebGPU take their own folders. DirectML has none yet: it lacks `GatherBlockQuantized`, which the published Qwen3 folders use
for the word table. `"no_file"` in the line of a runtime gives the reason that a run then tells. A folder with a plain `Gather` can run when you name it with `--file`.
With several providers the launcher selects the requested one explicitly. It keeps the publisher's options for a single matching provider. Check device support with `--try`
and a cached file. A mismatch with the model's reported device breaks the launch.

The Python wrapper times prompt evaluation through the first token. Time to first token
also includes applying the chat template, encoding and preparing the generator.
Decode speed uses only the later generation steps. The count includes a final end token.

On a Xeon E5-2620 v2 without AVX2, ONNX Runtime 1.32.0 generated 0.3 to 1.1 tokens a second
with 4-bit Qwen3 0.6B, depending on the thread count. On Linux, `grep -c avx2 /proc/cpuinfo`
counts lines that mention AVX2. It does not check for FMA.

On Android arm64, set `ANDROID_NDK_HOME` on the host to build `ortgenai_run` once per release. For a nightly clock set it before `clock.py on`.
GenAI 0.17.0 keeps ONNX Runtime 1.32.0 from `android/engine-pins.json`.
New releases need an Android AAR with a GitHub SHA-256 digest.
At 00:00 UTC on the third day after the GitHub release date, the highest final ONNX Runtime
version available on Maven by then wins. A fetch or scheduled run saves the pair under
`onnxruntime-genai-android` in the personal `packages.jsonl`. Dry runs and plan-only previews leave it unchanged.
The installer checks Maven's SHA-1 on the first download and records both SHA-256 digests before compilation.
It checks both digests and the installed files before reusing a cached program.
An installed copy works offline without the NDK.
The driver's `ttft_ms` runs from prompt evaluation through the first pick. Use it in
`prefill_tps.per_ms` for prompt speed. The `sum` rule adds generator setup for time to
first token and includes the later decode steps for total time.

## Machines

`{"id":"desk","label":"Desk","launches":3,"replies":5}`

`launches` sets starts per row (default 3). `replies` sets answers per start (default 5 on a
computer and 2 on a phone). `rest` sets the seconds between two launches (default 120 on a phone, 30 on a
Mac or Windows computer, 0 on Linux). The corresponding command options override these numbers.
An engine without `replies` always answers once. Use `--fact reply=later` or `--fact reply=first`
to select engines. Each selected program still gives all its replies.

On Android the runner also checks the battery before every launch. It waits up to ten minutes
for it to cool to within 1.5 °C of the temperature just before the first launch of the sitting.
Without either reading it skips this check. `--wait 0` skips the wait. If the battery is still
warmer, the record says so in `state.before.battery_warmer`. The page skips a comparison
when only one of the two programs has a launch marked this way.

When a nightly rule selects a machine by kind, it skips a whole row of that rule (model, bit width and processor)
only if the smallest known size among the chosen files exceeds `max_file_bytes`.
Platform limits apply per file and are the only limits for rules that name the machine and for manual runs.

`"processors":{"npu":{"add":["--npu"],"chip":"^SM[0-9]"}}` is for a processor that only some chips have. The expression is looked for
in the name of the chip, which an Android phone gives itself and which a line of `machines.jsonl` can say: `"chip":"SM8850"`.
On another chip there is no run and one sentence why. Where nobody says the chip, it is tried.
`"held":{"windows-x64":"its driver stops the computer"}` in the same place keeps a processor from being measured there, for that reason.
`"seen":["windows-x64"]` beside the words of a GPU is for a program that does not say which graphics card it uses. The tool then asks Windows,
while the program runs, which cards work for it. The launch counts only where one card did at least 95% of that work and no other card of the
computer has more memory of its own. The record of a launch on a Windows GPU that was not stopped names the cards, and for each the seconds of
work that were seen, all its engines added.

The order of the lines is the order of the machines on the page. When a newer machine takes the place of one that you measured
until now, put its line first and add `"behind":"desk-2"` with its id to the line of the earlier one. The tables of the earlier
machine then stand folded behind those of the newer one, as soon as the newer one has results that are shown. Nothing is compared
between the two. `"public":false` keeps a machine off the page until you take it away; a line `{"id":"inside","value":true}` in
`options.jsonl` of your own lists shows it to you alone.

## Nightly rows

With `python3 next/tools/night.py --until 06:00 --send --send-task 'native-benchmark-*'`, every task in a finished sitting must match the pattern.
Give several names or quoted shell patterns to allow any of them. The log names each sitting kept here and the task that excluded it, and a later `--send` without the filter can send it.

Each line of `nights.jsonl` needs an `id`, a `machine` (a name or `kind:Mac`, for example), a positive whole number of `days` and a `when` naming `model`, `processor`, `task` and `bits`.
Use a name or list for each. The launch defaults below describe the optional `set` and other conditions.
To add a phone to a rule, put its id in the `machine` list, for example `["phone-a","phone-b"]`.
To keep a rule for a whole kind except for machines with their own schedule, list their IDs in `except_machines` alongside `machine`.
Without `runtime`, all runtimes that fit are measured. Overlapping rules share a sitting and take the shorter interval.
When a row is due, all its runtimes are timed one after another, also those that a release comparison timed in between, so that their numbers can be compared.
Give `file` in `when` (one file ID or a list) to measure each named file on its own interval, outside the shared row and its release trials.
If `when` also names a `runtime`, only that program takes its turn separately. Another program can still use the same file in the shared row.
Include a row with `"trial":true` for each runtime to compare new releases against the standard.
Keep these few, as all of them have to pass twice, and a short window may be over before they do.
A missing prompt, file or program makes the trial wait. Removing a trial row ends that requirement.
If a processor or build disappears from the runtime, a measurement still counts until its row is due again.
A release that is slower with another model only
still becomes the standard; the watch names that row after its next measurement.
A runtime can give `every` in days to space the starts of trials. By default every release can start one.
Use the same ID in `mine/lists/nights.jsonl` to replace a rule. Adding a new model with files writes 28-day rules alongside it.

## Launch defaults

A runtime or machine can give a list of rules. A platform or build can replace the whole runtime list, even with `[]`.
For example, the following rules on a machine select a CPU build and set a GPU variable.

```json
"defaults": [
  {"when": {"runtime": "llama.cpp", "processor": "cpu"}, "set": {"build": "snapdragon"}},
  {"when": {"runtime": "llama.cpp", "processor": "gpu", "from": "b13642"}, "set": {"environment": {"GGML_OPENCL_FA_GMEM": "1"}}}
]
```

All fields in `when` must match. Leave it out to apply the rule every time.
For `processor`, `build`, `model` and (on a machine) `runtime`, give a name or a list of alternatives.
Both `from` and `through` include the named release. Numbers in `b13368`, `v0.21.0` or `0.21.0` compare in order,
and `"through":"v0.20"` holds for every `v0.20.x`.
Unnumbered builds such as `main-1a2b3c` follow all numbered releases.

In `set`, use a key from the runtime’s `settings`, or specify `build`, `before` or `environment`. A null runtime setting omits its command-line arguments.
In a rule with `from` or `through`, null marks a setting as unsupported for those releases. A `--fact` override cannot enable it.
For example, `"before":["taskset","f0"]` starts the command with those two words.
The last matching rule wins for each name, including each environment variable.
The runner applies runtime rules, then the machine's `threads`, then machine rules, then `--fact`.
On Linux, CPU runs normally use one hardware thread per core on a single processor, subject to the process’s CPU quota.
If the engine accepts `threads` and no rule sets it, the runner uses the available thread count, respecting CPU affinity set by `before`.
The setting `rest` of an engine is the seconds between two replies of one launch.
Use a capitalized variable name such as `--fact GGML_OPENCL_FA_GMEM=1` to set a variable directly.

A processor's own `environment` overrides the program's values before these choices.
The plan and record keep the chosen settings, including prefixes as text and variables by name.
Constant program and processor variables stay out. A path such as `{folder}/lib` expands only at launch.
Runs from a saved plan use its settings even if the rules have changed.

## Platform defaults

Add any of these lines to `mine/lists/platforms.jsonl` or to the shared `next/lists/platforms.jsonl`. The shared list turns on three settings for a Mac, `first_text`, `keep_litert` and `start_before`.
Use a machine id in place of `kind:Mac` to override one setting for one machine.

`{"machine":"kind:Mac","setting":"reply_wait","value":0.2}`

Wait this many seconds in addition to any engine `rest` between replies in one launch, outside the reply clocks. Fixed-length tasks and launches that request just one reply skip this extra wait.
The plan and record keep `reply_wait` separate from `rest`. The page shows the pause beside later replies. Where a line of `cautions.jsonl` says so, their speeds have an order only among other paused replies.
A new record of a Mac without the field had no pause. One of an iPhone had one of 0.2 seconds, because the app waited without writing it down; it gives 0 where there was none.
If a program cannot wait, the record says so in its notes.

`{"machine":"kind:Mac","setting":"first_text","value":["short-chat*","long-context*","endurance-chat-*","chat"]}`

For text questions on a Mac or iPhone, the page shows the time to the first visible text and the prompt token count divided by that time in seconds.
The page ranks prompt speeds by each engine's own clock and leaves the order open if either engine did not time every prompt in the comparison. If a pass lacks `outside.first_text_ms`, both displayed numbers are left blank.

`{"machine":"kind:Mac","setting":"keep_litert","value":true}`

LiteRT-LM's Python program keeps the files that it builds for a model on disk until the sitting ends, in a folder for each task and way to run.
One start for a single token fills the folder and does not count. If a successful start still builds files, the runner logs it and repeats it once per folder.
The record says `kept_files` is `made` if that start built files too. It says `none` if the folder stayed empty.
For `read`, the files must be nonempty and keep their identities, sizes and times. XNNPack must also name a saved weight file it loaded.
On a Mac each start gives LiteRT-LM's saved GPU program a new change time, also when it only reads the file. That alone does not make it `made` when the log says that every part of the model on the GPU came from the saved files.
Empty or missing files and unconfirmed loads give `unknown`.

On Mac, Linux and Windows, `keep_litert` applies to both CPU and GPU runs. For text questions the first reply gives prompt speed, time to first text or token and total time only when `kept_files` is `read`, or `none` where LiteRT-LM keeps no files. The same holds for its memory in both replies.
On a Mac the first reply to such a question, or to one of fixed length, gives neither of them, nor a total time, for any runtime: it is faster or slower with the programs that ran before it (`mac-first-order` in `withheld.jsonl`).
That line asks for a `start_before` that no record has, so that it also holds back a launch after the same start until such numbers have been checked. The value `same` in its `unless` lets those through.
On a Windows CPU, the log must also say that the program loaded the same weight file.

When a task has no measured times, the night planner includes the waits the program can actually make between replies.
It allows one extra start to fill each LiteRT-LM folder and a rest before the first measurement. With a recorded time for the task, it uses the median without adding the reply waits again.

`{"machine":"kind:Mac","setting":"start_before","value":"same"}`

On computers, start the same program with the same file, settings and question for one token before each launch. Rest at most 5 seconds before that start and as usual after it.
llama-bench reads the prompt once instead. A short start that gives no token, or as many as the launch itself, does not count as one.
On a Mac the first reply gives prompt speed, time to first text and total time only if that start succeeded and the launch came next within 120 seconds.

## Withholding measurements

Each line in `withheld.jsonl` removes the listed `measures` from new records for a `machine` or kind and matching `tasks` (names or shell patterns), unless the record has the field and value in `unless` (or one of a list of values).
Omit `runtime` for all runtimes or `reply` for both `first` and `later`. To add a rule in `mine/lists/withheld.jsonl`, give it a new `id` and write the reason for the details in `says`.

## Tasks

`{"id":"question","label":"My question","prompt":"./question.txt","tokens":128,"says":"phone|cloud"}`

`prompt` is a UTF-8 file with the question, `tokens` the longest reply. `prompt_tokens` is the length of the question as the
records tell it: the room to reserve is chosen by it. `family` puts tasks of one kind together.
`says` is an expression that every right reply holds somewhere, in capitals or not. A launch whose reply lacks it counts, and the
runner says so on the screen. That can show a program that lost the question, and never says that an answer is right.
`"answer":false` is for a task whose reply nobody reads: its launches are whole without one.
`numbers` names the measures that a launch of the task has to give before it is whole. Without it that is the reply speed.

Tasks with `"family":"native"` use fixed token counts. On an Android CPU, llama.cpp and LiteRT-LM
(from v0.21.0) use the same 120-second rest between replies as for short chat. Set `--fact rest=SECONDS`
to change it. The rest between launches is a separate setting.

## Facts, defaults and columns

`{"id":"draft","label":"Draft model","words":"with a draft model","usual":false,"apart":true}`

`{"fact":"context","runtime":"example-engine","machine":"*","usual":[2048,4096]}`

`{"id":"4bit+draft","label":"4 bit, with a draft model","when":{"bits":"4","draft":"*"}}`

Facts with `apart` set to false stay beside the result. A usual value makes no column.
In `usuals.jsonl` an exact runtime and machine win, followed by runtime alone,
machine alone, both wildcards, then the fact's own default.
A list of usual values accepts any of them. A missing fact takes its usual value,
and the word `usual` always means it.
A missing separating fact without a default shows as “not told” and never matches `"*"`.
The usual reply is `later`. Set `reply` to `first` for the first reply after the program starts, and to
`after start-up` when the program made a short run of its own before it.
In `columns.jsonl`, list exactly the remaining facts. An exact value wins over `"*"`,
which accepts any reported unusual value and gives each value a line of its own. Extra conditions get their own heading.
`words` of a fact is how a value reads in a heading that the program makes itself: one text with `{value}`, or an object with a
text for each value and `"*"` for the others: `{"first":"first reply","*":"{value} reply"}`.
`under` names the column below which this one is folded when the same model has numbers there. No number is left out.
A number or a truth value equals its text.
Try `python3 next/read_lists.py column bits=4 kv_cache=8bit`.

## Measure fixed token counts

```sh
python3 next/run.py --model qwen3-0.6b --runtime llama.cpp litert-lm --processor cpu --task native-benchmark-1024x256 # network
```

These runs keep token counts and speeds without an answer. Use `--fact prompt=text` with LiteRT-LM
to fill the input from the long text for that length. On an Android CPU, `--fact ynnpack=1` asks for
YNNPACK and `--fact ynnpack=0` turns it off. Each choice gets its own column.
On Windows and Android, llama-bench starts twice. It reads the prompt, then times generation
with that many tokens already in context. Its first timed decode has no matching prompt speed.
With a rest on Android, the second command runs one test per reply. `--delay` waits before
each test, including the first, with the model loaded. The depths are one token apart, the last at the full length,
because llama-bench reads the prompt again only for a new depth.
The later result uses the second decode on a phone and the median of decodes two through four on Windows.

## What the comparison reads

`{"machine":"*","processor":"cpu","measure":"decode_tps","task":"*","percent":5,"least":0}`

`{"runtime":"example-engine","release":"v1.2-test","order":null,"label":"test build"}`

A line of `widths` says how far two numbers must be apart before one is called faster. Each of its four
key fields takes an id or `*`, and `machine` also `kind:Android`.
A line of `releases` gives a release its day, its place in the order or a label. `"order":null` says that it is no release.

The shared `standards.jsonl` starts empty. Until a line fits, `week.py` compares with the last release it finished.
On switching to this tool, give the standard you already use. From the repository root, for example,

```sh
python3 next/add.py line standards '{"runtime":"llama.cpp","machine":"kind:Mac","release":"b13683"}'
```

This starts your own history in `mine/lists` (or `BENCH_MINE`). Add `--shared` to start one in `next/lists`.
The first line for each place in each file has no `since`. Use a machine id or a kind such as `kind:Mac`, `kind:Linux`,
`kind:Windows`, `kind:Android` or `kind:iPhone`. Include `processor` or `program` only for a separate standard there.
For example, MLX Swift can use `"runtime":"mlx","program":"mlx-swift"`.

Keep every line. For each move, even a return to an earlier release, append a dated line with the same command.
For example, the following line takes effect when January 4 begins on the computer that measures.

`{"runtime":"llama.cpp","machine":"kind:Mac","release":"b13684","since":"2027-01-04"}`

Your own history takes priority. Within a file, an exact machine wins over its kind, then more specific processor
and program choices win. The latest effective day decides within a place. A place can move only once per day.
After every trial row has two good runs since its last slowdown, with at least 6 hours between their starts and the same speed against the older release
within the page widths of the two runs, `week.py` appends to the file that supplied the standard. For a machine with `"public":false` it keeps the history for that machine
alone in your own lists. A dry run only reports the decision.
If the newest run does not agree with the one before it, another run follows. Four good runs decide in any case.
Two slower runs of a row, at least 6 hours apart and with no good run since, end the trial when there is a newer release.
Both runs must use the current file revision, prompt, reply count and launch settings. Editing a note leaves a run valid.
If either release fails to run, the row still needs two good comparisons. A selection tries it again.
Different rows can pass in different runs. Both releases must finish in turns with speeds for the first and later replies
they give, no wrong answer, no slowdown beyond the page width and no request from the watch to measure a speed again.
A release that needs more memory can still become the standard. The watch names a clear increase.
A run does not count when another program ran beside the older release alone and the newer one is not slower, or beside the newer one
alone and that one is slower. The next night measures both again.
If only the new release misses the topic of the question in a counted reply, the trial stops for you to check the answers.
If they are right, add a dated line for that release. Otherwise the next release takes its turn.
If both releases miss the topic on that row in the same run, the warning does not decide the comparison.
An empty file `standards.hold` beside your `standards.jsonl` keeps all standards where they are. The comparisons go on until a release has passed,
and after you delete the file the next run moves to it.
After a return to an earlier release, two good runs make the newer one the standard again. To stay on the earlier one, keep `standards.hold`,
or give the newer release a line of `releases` with `"order":null`.
Without a standard a release is also measured alone on first use and after 28 days. Start your own history before
scheduling measurements if you only follow the repository. Adding a standard checks the release lists and asks
the publisher if necessary. Page builds work offline.

A line of `asides` names a reason why a number stands behind others.
An optional `machine` limits that preference to one machine or kind. The word stays visible on other machines.
With `"compare":"both"`, a number with this word can be compared only with another that has it too.
Its `id` is the word itself. One `*` in it stands for any text. `measures` keeps the word to some measures, and `"wrong":true`
says that the value itself is wrong at these: it is shown with its word and compared with nothing. `also_at` shows the word at further measures,
where it changes nothing. `alters` belongs to an older way of measuring: the measures that it changed, all of them without it. **Same day**
leaves out only these. `"spoiled":true` says that the reply itself went wrong:
the page gives the speed of such a reply no colour.
The line about a clock that moved reads `state.during.clock_mhz`: on Linux on x86, the `low`, `middle` and `high` clock in MHz of the cores that a launch on the CPU worked on,
read once a second while at least half of them were busy, also with other people's work, at least ten times, and `steady`, the mean as a share of the highest. With fewer readings, or where the system does not say the clock, the record has no such field.

A line of `cautions` is a sentence for two compared numbers that differ in one thing, its `fact`. With `percent` no order is
stated while the lead is not larger than that, with `"percent":null` never, and without it the sentence stands beside the order.
`unknown` is the sentence where one side did not say. The places are written as in `widths`, and may be left out.
`reply` is `first`, `later` or `after start-up`, and `bytes` the size from which on it holds. For the fact `set`, `wide` stands for `percent` where one side was
measured before a repair of the bench, and `null` stands for both where a line of `repairs` says that this one `moved` the numbers.
For the processor of a phone the percents of the fact `set` were counted between sets of runs. `null` stands for them where one of the two sets was left out of that count.
A line of `bounds` says what the number of one `launch` could be at in one `measure`: `low` and `high` (null = open on that side)
and why, in `because`. With `takes` = `mark` it can take the mark of another runtime's number, with `weak mark` only one that would
not hold either with all other lines read together. Without it the sentence stands alone. `"estimated":true` = worked out with the
ratio of another run.
In a line of `runtimes`, `counted_apart` names the programs whose releases have an order of their own. All others share one.
The page and the watch compare release speeds only within the program that ran the model. In `ways.jsonl`, a cut for every measure also rules out reporting a possible loss across a change of program or runner.
The numbers stay in the table for comparisons between runtimes.
`"between":false` in a line of `measures` keeps a measure on the page and out of every comparison of two runtimes.

A line of `answers` gives the verdict `ok` for one file `mark`, with the score in `text`.
The optional `count` is the path from the repository root to the count in `results/school-maths`.
Where a file was held against an MLX file, `against` is the path to that MLX count.
Older marks may have neither path. Neither path appears on the page.
`uncompared` means the file was counted, but no MLX file of its model and size was, or nobody knows its width,
or the count of the MLX file cannot judge a lighter file: fewer than 60 right answers, or another token limit.
Run `python3 next/answers_list.py` to renew the list, or add `--check` to check it without writing.
Both commands report damaged counts and exit with status 1 before writing anything.
If a count was deleted, renewal leaves lines that still depend on it intact.
The page uses current counts. If a cited count disappears or is damaged, or if the count of
another file lies at its path, a count of the same file from a later day can replace it. Otherwise
a failure keeps its score, a pass needs its own count, and it becomes `uncompared` if only the MLX
count is missing. To move a count on purpose, take its line out of the list and renew. Without the counts folder
only failures survive from the shared list. Personal verdicts still take precedence.

A line of `forms` tells of another public form of a runtime that was measured to be faster than the one of a number: the
`runtime`, `machine`, `processor`, `model`, `task`, `release`, `file` and `measure` (each an id or `*`, `file` the mark of its content),
how many `times` as fast (null where nobody says it), and in `says` the rest of the sentence "another public form of <the runtime> ...".

A table without orders reads only the lines of `forms` with `other`, and a table with orders passes over them. Such a line names a public file that may decode
faster than `file` and that nobody timed in the same task there: in `other` its mark in `files`, or several marks where any of them would do; in `name` the kind of file, in the same words for
every model and not beginning with a digit; in `says` the ground, as "on the Mac Studio (M4 Max), with 1,024 tokens in and 256 out, it decoded 1.09 times as fast". It is for one `model`,
with `"measure":"decode_tps"`, `"release":"*"` and `"times":null`. `machine` can be a kind, as `kind:Windows`.
Every file in `other` must have a kind the runtime can load. A wildcard covers only
runtimes that load all of them. The build reports and skips faulty lines of `forms`.
The sentence stands beside a reply speed while the table has no number of any of these files for the same machine, processor, model, task and runtime, whatever the release and
also in Details alone. It is not there when all of these files failed the check of their answers. A file whose answers nobody checked can be named.
Timing under any listed mark, including a revision or a name, counts. The newest count
across the marks decides whether a file failed. Only where no mark has a count can
a failure under an older name keep the file out.

The options are `across`, `bounds_asked`, `fastest_by`, `inside`, `links`, `orders`, `title`, `legend` and `source_base`. Each takes one kind of value.
Another name or another kind breaks the list: a wrong `inside` could show what is not public.
`fastest_by` says what the view for the fastest run goes by. With `reply` it is the reply speed: of the numbers that may stand there the one that writes
fastest, and the newest one where two are equal. A cell without a reply speed goes by the time of the whole reply. With `time`
that time decides everywhere. With `measure` each column has its own fastest number.
With `orders` false the table compares no two numbers: `pairs.json` is empty, and no cell and no row says which of two is ahead.
`bounds_asked` lists the measures checked for uncertainty bounds, including checks that produced no new entry in `bounds`.

## What the page says

`{"title":"Phones","text":"A phone slows down as it gets warm.","link":"https://example.org/","table":{"kind":["Android"],"one_day":false}}`

A line of `notes` is an explanation of the page. Its title leads to `link`. With `table` its text alone stands below every
table of a machine of these kinds, while the page's switch for one day has that value. `"table":{"machine":["my-machine"]}` puts it below
the tables of these machines alone; `kind` and `one_day` can then be left out, and the note stands in every view.
`words` holds the short words beside the numbers: `{"text":"own build","place":"details"}`. `place` says where a word stands on the page: in the `details` of a number, or in the `head` of the table, once.
Use `"letter":true` only with `"place":"head"`. It marks affected results with a letter and prints the explanation below the table even when the comparison is conclusive.
`{"runtime":"example-engine","release":"nightly-*","label":"nightly"}` in `short_names` is the name of a release in a heading,
`*` stands for any text. Add `program` to limit the name to one program and give it its own key.
Without `program` the name applies to every program of the runtime.
A column that no line names has the id `fact=value`, joined by `+` in the order of the facts: `bits=4+kv_cache=8bit`.

## Files of the tracked models

`models/tracked-models.json` names the files that this repository measures again and again. `python3 next/tools/first_on.py --dry-run`
lays it beside `files`. It names each line that it would change, each file that has no line here, with the command that adds it, and each place where a run would still take
another file than that list does. It ends with 0 when no such file and no such place is left, even if lines would change. Without `--dry-run` it writes the places (`first_on`) into the lines.

## Edit from a program

`next/add.py` asks nothing back. With `--shared` it edits these lists instead of `mine/lists`:

```sh
python3 next/add.py model ORG/NAME --shared
python3 next/add.py file hf:ORG/REPO/PATH --model ID --shared --first
python3 next/add.py remove files ID --shared
python3 next/add.py remove models ID --shared
```

For `model` and `file`, exit 0 means every requested entry is complete. Shared lists refuse unread files and exit 2 without writing.
Personal lists may save incomplete entries. Exit 3 names what was missed and gives a retry command.
A dry run of `model` or `file` reports the same status. One of `line` does not check the fields of the entry. If you set `BENCH_MINE`, create that folder first or use an add command to create it.
`check` ends with 1 when a list has a fault.
Remove the files of a model first. Keep lines that results name, since their numbers need the name and the width.
