# How many answers were right?

`./bench answers Qwen/Qwen3-0.6B --set w4`

This chooses the files of [the comparison](compare.md), downloads missing files
and checks their contents. Use a short name from `./bench compare --list` or
a full model name. Add `--dry-run` to see the files, sizes and time first.
To ask just one program, add `--runtime litert-lm`, `--runtime llama.cpp` or
`--runtime mlx-swift`. You can give that option more than once.

Use the programs for [the four short questions](model-list.md#adding-a-model).
On Linux the downloads from `./bench setup` work too. Otherwise put
`llama-server` on your path or install `litert-lm-api` in the Python that runs
the command. MLX folders take `mlx-lm` on a Mac or on x86-64 Linux.
On Linux with an NVIDIA card, install `mlx[cuda12]` or `mlx[cuda13]` to match your CUDA version.
MLX defaults to the GPU and the others to the CPU. To choose, add
`--backend cpu` or `--backend gpu`.
On Linux a GPU count records a recognized NVIDIA card name if `nvidia-smi`
lists just one card with `CUDA_VISIBLE_DEVICES` unset, or if `CUDA_VISIBLE_DEVICES`
selects one card by UUID or unique UUID prefix, or by a listed index when all
the cards have the same name.

The number beside a speed is how many of the first 300 questions of the
GSM8K test set the file answered with the right number. Add `--questions all`
(or `--questions 1319`) to ask the whole test set. Choose the files before
looking at their first counts. Each question starts a new conversation.
The prompt asks for the steps and a final line beginning with `####`.
The program takes the most likely token each time and switches thinking
off where it can. If an MLX file starts to think all the same, because its
chat template has no switch for it, the prompt ends with a closed empty
thought from then on, as the templates of Qwen3 write it.
A reply cut at 2,048 tokens counts as wrong. Some files also have to fit
the question into that space. The record and the results page say when.
An empty reply counts as wrong. If the first three replies of a normal count
are all empty, the command ends the count and the next attempt starts at
question 1.

This checks the final number. It says nothing about whether the steps were
sound, how well the file writes, or how fast it runs on another device.
Between two files, only questions that one alone got right
can tell them apart. The results page's exact two-sided sign test uses all 1,319
questions when both files have that count, and the first 300 otherwise.
It calls a gap when the chance of a split that uneven or worse is below 5%.
Files can have different room for a reply. The words about such a pair name
both rooms and the replies that had not ended, because each count is what the
file did under its own condition. Only room that the file itself sets counts.
For comparisons with a whole-set count, a result with no gap gives a 95%
interval for the difference in percentage points.

When a file was counted more than once, the results page takes the newest version
of the program, and of that version the count of all 1,319 questions.

## Eight questions at a time

`./bench answers Qwen/Qwen3-0.6B --set w4 --together`

With `--together`, MLX and llama.cpp answer 8 questions at a time. Each
question keeps its own conversation, the same room and the same limit.
The count takes a fraction of the time. A program then computes in another
order, so single replies can differ. The record says how it was asked.
Of two counts that are otherwise alike, the results page takes the one asked
question by question.

LiteRT-LM answers one question at a time. So does a kind of model that was
not yet asked both ways. `TOGETHER` in `scripts/answers.py` names the kinds
that were. We asked one file of each kind 300 questions, one at a time and
eight at a time. No file showed a gap by the test above. Over all files of a
program the difference lay within 3 points with 95% confidence. Other files
may behave differently. To try another kind, count a file without the option,
then count it with `--together --kinds gemma3` and compare. On llama.cpp the
8 rooms need the memory of a context eight times as long.

## Right answers beside the speeds

The results page shows every count, also one that no other file in the row can be compared with.
On a wide screen the count sits under the reply speed. On a phone it sits beside the speeds.
The line below a wide table counts the reply speeds that still lack a count.
A model that its publisher made for one other job, such as translation or reading
text in pictures, is not asked these questions. `models/not-asked.tsv` names these
models, each with its publisher's page and words. The place of the count then says
what the model is made for. This holds for all files of the model in every runtime.
A model without a line there is asked, also one that can see pictures besides
answering questions. If a line is wrong, change that file. No command writes a line:
a tag on the Hub is no proof, as models that answer questions carry the same ones.
For a new model with the task or tag translation, or the tag `ocr`, `model_list.py add`
and `./bench track` say which one they saw. The model is asked all the same, until a person
who has read the publisher's page writes the line.
A new file of such a model that is lighter than MLX's waits, as nothing shows how well it answers.

The same rule applies to the front file and the orders. Files first measured before
2026-12-25 keep their place, except in `next/`, where a count decides for every file.
For newer files, compare the bits read per weight for
one reply token with the lightest tracked MLX file of the same model and size class.
If MLX has no file of that size, take the lightest one of the model in any size.
A lighter file waits for a count that is higher or shows no gap by the test above.
A count of 300 or 1,319 questions serves.
It decides only where the MLX file has at least 60 right: with 60 right, 300 questions find a file that
lost a third of its right answers in about two of three cases, with 11 right in about one of ten.
Below 60 of 300 `./bench answers --missing` asks both files all 1,319 questions. If the MLX file
still has fewer than 60 right, the lighter file goes on waiting and is not counted again.
A file at least as heavy can lead at once. So can a file of a model without an MLX file.

Run `python3 scripts/front_files.py` to see which faster files are waiting and why. With `--waiting` it lists only those that need a run
with a newer release.
This reads stored runs. It also says how many files wait for a count. The command
fails if one of them is not in the list of `./bench answers --missing`.

Where the MLX file gets fewer than a fifth of its questions right, a sentence says that
the counts say little about how good a file is. It also stands where that file has no
count and no counted file of the model reaches a fifth.

## How long to allow

At six seconds per question, budget about 30 minutes on a laptop for a
1 GB file, or 132 minutes for all 1,319 questions. Long replies can take
much longer. Use `--hours` to give an all-questions run a time budget.
The command prints the path to a local `.work` file in `.dashboard/answers/`
or the folder you give with `--out`. It saves each full reply there before
asking the next question and keeps the file when the run finishes. With
`--together` it saves the replies in the order of the questions, so a stop
loses the replies that wait behind a longer one.
Stop with Ctrl-C or a plain `kill` and repeat the command to continue. To ask
again from the start, use `--out` with a fresh folder. An all-questions run can use
an earlier 300-question work file and start at question 301. It starts
at question 1 if only the published count is there. If stopped after at
least 300 replies, it writes the first 300 as a count and keeps the work.
For a quick trial, add `--questions 5`. Short counts stay in the work folder.

`./bench answers --missing --hours 3 --max-gb 2` asks files up to 2 GB
whose speeds have no count. The list also holds each faster file that waits for
its count, and the MLX file it is compared with. These come first. Then come the
other files, whatever their runtime: the one whose count fills the most places on
the page first, and of equal ones the smaller file. Files that their repositories
have replaced since come after all of these, in the same order (a folder of MLX is not
looked up for this). A file that looks broken
gets no count: the same reply to every question, no right answer, or the same number
(or none) in more than half of the finished replies. Add `--dry-run` to see the list. With
`--runtime mlx-swift` it asks only the files of that program. Without the
limits it tries every file that fits this computer. A size missing from the lists is
estimated at one byte per weight and checked before download.
The plan estimates how long each count will take. With a time budget,
a fresh count starts when at least 30 minutes remain. A count with saved
replies can resume with any time left. The command reports when time runs
out. Run it again for the rest. `--missing` by itself uses 300 questions.

The dashboard's Linux machine can count after its weekly list and on mornings
when it has no list or release to measure. This is off. To turn it on, add
`"answers": {"hours": 8, "max_gb": 4, "free_mornings": true}` to `linux-cpu`
in `ops/dashboard-v1/schedule.json`: up to eight hours, for files up to 4 GB.
Leave out `free_mornings` to count only after the list. A measurement
can cut a count short. The next count uses the replies saved on the machine.

## Every night by itself

Try the command with `--dry-run` first. Choose hours when the computer is
free. On Linux, put this line in `crontab -e`, replacing the path to the checkout.

```cron
0 1 * * * cd /path/to/bench-checkout && ./bench answers --missing --hours 8 --max-gb 4 >> "$HOME/answers.log" 2>&1
```

On a Mac, run this once from the checkout.

```sh
./bench answers --missing --hours 8 --max-gb 6 --install-schedule
```

A waiting file needs the count of its MLX file too, so `--max-gb` has to fit both.
MLX's file of Gemma 4 E4B has 5.15 GB.

Both start at 01:00 local time. Cron misses a start during sleep. On a
logged-in Mac the launch agent can start on waking, even in the daytime.
The budget runs from the start. With nothing missing the command prints
`No counts missing.` and exits successfully. If none of the missing counts
can run here, it gives the reasons and also exits successfully. If a file
fails, the exit code is 1 when another count finished and 2 when none did.
Running out of time does not count as a failure. Read `~/answers.log` on Linux
or `~/Library/Logs/edge-llm-bench/answers.log` on a Mac. The next run can use
the saved replies. Counts stay in this checkout.
To stop, delete the cron line or run `./bench answers --missing --remove-schedule`.

## Add a count to the results

A full run writes one `.jsonl` file per model file in `results/school-maths/`
under the day it finished. Its single line says what ran and gives the results
in question order. Whole-set records end in `__gsm8k-1319.jsonl` so they
can sit beside the 300-question records. The `questions` field names the
span. The `said` list has one string for each question. Each string gives the number the [scoring rule](../scripts/gsm8k_answer.py)
found in the reply, or `""` if it found none. The `no_number` field counts
the empty strings. Only the local work file holds the replies.

To check the count, compare each entry in `said` with the number after
`####` in the corresponding answer in the [test set](../evaldata/gsm8k_test.jsonl).
Ignore commas and trailing zeros after the decimal point. Check
`cut_replies` too, where `0` means the first question. Write a `1` for a
match on a reply that finished and a `0` for anything else. The digits
should match `right` exactly. Count the ones to get the score.

Check the replies in the work file and run `./bench page`.
The count belongs to speeds with the same runtime and content.
For MLX, a tracked folder and any of its public weight shards count as
the same content when their pins give the same repository and commit.
Use `git status --short results/school-maths`, then `git add` with the
new file's path and commit it. Leave the work folder out.
