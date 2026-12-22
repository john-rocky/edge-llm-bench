# The model list

`models/tracked-models.json` is the one list of the models this bench follows: why each is there, its file for
each runtime, how many bits each weight group of that file is stored at, whether the file answers, and which device
cannot hold it. Tables that measure these models are generated from it. No speed is stored in it.

```bash
python3 scripts/model_list.py check                                   # also in CI
python3 scripts/model_list.py counts
python3 scripts/model_list.py gaps                                    # GGUF and MLX files to make
python3 scripts/model_list.py gaps --runtime litert-lm                # LiteRT-LM files to make
python3 scripts/model_list.py add ORG/NAME --why pipeline             # find files, read bits, read the licence
python3 scripts/model_list.py intake                                  # a proposal from the Hub; writes nothing
python3 scripts/model_list.py licence ORG/NAME --note "what the text allows"
python3 scripts/model_list.py answer results/answer-check/DATE/*.json   # take the records' verdicts
python3 scripts/model_list.py write                                   # regenerate the tables and the catalog
python3 scripts/model_bits.py --compare FILE_A FILE_B                 # two files, group by group
```

## Why a separate set of same-bits rows

The rows of `matrices/dashboard-text-v1.cells` run each runtime's published file as it is. Their recipes differ, and
each row says so. Such a row shows what a user of that file gets. It does not show how two runtimes compare, because
one may read fewer bytes per token than the other.

A same-bits set answers the second question. In a set, every runtime's file stores each weight group of the text
decoder at the width the other runtimes store that group at:

| Set | Body | Output head | Token embedding | Seen as |
|---|---|---|---|---|
| `w4` | 4 | 4 | 4 | INT4 everywhere; `Q4_0` or `Q4_K` in every tensor; MLX 4-bit |
| `w8` | 8 | 8 | 8 | INT8 everywhere; `Q8_0`; MLX 8-bit |
| `w4e8` | 4 | 4 | 8 | INT4 with an INT8 embedding table |
| `w4h8` | 4 | 8 | 8 | INT4 with an INT8 embedding and head, or one INT8 table tied to both |

The body is every weight of the decoder outside those tables (matrices of 65,536 elements or more; smaller ones and
vectors are not counted). A per-layer embedding table, where there is one, must
be stored at the embedding's width. A group counts as stored at one width when at least 98% of its weights are.

Every file of a set must also hold the same number of weights in its body and its tables, 1% apart at most. A file
without a table, with a shard missing or read wrongly stays out that way. A file whose form the reader does not know is
listed under `unread` with the reason; its bits are never guessed. A next-token drafter stored beside the decoder is
not counted.

Average bits per weight with scales and zero points still differ a little inside a set (INT8 per channel is about 8.01, `Q8_0` is 8.5), so
`models/file-bits.json` keeps that number too.

Bits are read from the file's own headers. A name is not enough: several `Q4_0` GGUF files on the Hub keep the
embedding at 6 bits and some layers at 5, and an MLX "4bit" folder can hold modules at 8.

## Fields of one model

| Field | Meaning |
|---|---|
| `id`, `name`, `base`, `released`, `params_b`, `added` | the model's own Hub repo, the date that repo was created, the date it entered this list |
| `base_revision` | the commit SHA (40 hex digits) the Hub reported for `base` when `add` last read it. Older entries may lack it until the next read |
| `mac_row_minutes` | optional planning estimate for one four-run Mac payload row, including launch and teardown but excluding the inter-row cooldown. A positive whole number of minutes, rounded up from the slowest row of that model on the M4 Max (initially the 2026-12-21 part k sitting). |
| `why` | `core`, `weekly-v1`, `aa-phone` and `aa-desktop` (on the Artificial Analysis phone or desktop page), `named` (a team member asked for it by name), `pipeline` (a conversion that passed its checks) |
| `licence` | the Hub tag, the licence and policy files and their hashes (a changed or added one ends an approval), and either `read` (the date its text was read; a standard Apache-2.0 or MIT text is recognized, any other text waits for a person) or `declared` (the Hub tag says Apache-2.0 or MIT and the repo ships no file: enough to measure files others published, not to make or host one). When the publisher's card or README says Apache-2.0 or MIT in a sentence of its own, not only in the tag, a person quotes that sentence and the revision with `licence --note`, which sets `read`: a made file may then be made and hosted, its card quoting the same sentence beside the standard text |
| `files` | per file: runtime, repo, file, revision, content hash (for an MLX folder it covers the config, the tokenizer and the template too), size, the set it belongs to, and `answers` |
| `files[].answers` | per backend: pass or fail, the device, the date and the record of `scripts/answer_check.py` (four short questions, whole answers kept) |
| `sets` | per set and runtime: the files in it, or `missing` with the reason and the nearest files |
| `unread`, `litert_repos` | files that could not be read, each with the error; repos that hold this model under another name |
| `mlx_repos` | MLX repos of accounts the search does not read for MLX, each read by a person (`add --mlx-repo`); the name must still be the model's |
| `skip` | devices that do not run this model, each with its reason |
| `not_made` | why the bench makes no file of its own for this model where no public file matches (optional); the table prints it beside the missing set |
| `follow` | LiteRT-LM files (`ref` = ORG/REPO/FILE.litertlm) and the platforms (`on`) whose weekly table runs them on the GPU every round, whatever their bits and whether or not the model is in the weekly round, so a rebuilt file is measured again on each engine version; on the Mac and the iPhone the id is the ref without `.litertlm`, entered in `models/extra-catalog.json`. These are LiteRT-LM rows alone, not same-bits rows. `bytes`: the file's size, for a file that is not among the model's `files` |
| `thinking` | the `enable_thinking` value passed to llama.cpp's template; null passes nothing |
| `weekly_ids` | model ids the weekly tables use that are not in a tracked file's repo |
| `weekly_round` | which table the rows go to. Meant for: true, once a week; false, when the model enters the list and when a runtime's version changes |
| `retired` | the date and the reason a model left the rounds; it gets no rows, and its entry and results stay |
| `rows_in` | the hand-written table that already holds this model's same-bits rows; none are generated |
| `rows_in_sets` | the sets that table covers (optional; all of them when absent). The other sets get generated rows |
| `choose` | files a person named for one platform (`on`) and one `set`, each with its reason (`why`), printed in the table; at most one per runtime. The rows of LiteRT-LM on a CPU keep the usual order, and so does every row whose named file has not passed the answer check. `export` does not read this field |

## When a row is written

A set's rows go into `matrices/dashboard-tracked-v1-<platform>.cells` (`weekly_round` true) or
`matrices/dashboard-tracked-onchange-v1-<platform>.cells` (false) when all of these hold:

1. every runtime has a file at the same bits;
2. one file of every runtime passed the answer check and failed it on no backend (an Android table runs two of the three runtimes, and waits for all three);
3. the licence was read, or is a declared Apache-2.0 or MIT;
4. the device holds the largest file the table runs (`devices` gives each limit and where it comes from). An Android
   row excludes a device that does not; a Mac or iPhone table, whose rows take no such exclusion, has no row then.

Otherwise the table carries one comment line with the reason: for a complete set that waits, and for a model with no
complete set. `counts` and the `sets` field say it for every set. Above its rows each set names the first 12 digits of
the revision and of the content hash of its files. The runners fetch by repo and file name and do not compare that hash yet. The one session anchor of
each table is a drift reference with no claim about bits, and needs none of the four. The Mac yardstick and the iPhone app take the new ids
from `models/extra-catalog.json` (`BENCH_EXTRA_CATALOG`), so a new model needs no new app build unless its
architecture does.

The Mac part k rungs are generated from the weekly Mac rows in their existing order, one model at a time. Each
sitting budgets 30 minutes, allowing four minutes for its anchors and other sitting overhead and charging each row
its estimated time (scaled by its `runs`) plus its cooldown (30 seconds by default). A model without a measured
estimate uses one minute per billion parameters rounded up for a four-run row below 10B. At 10B or above, or with
unknown parameter count, it gets one payload row per rung until measured. A row that alone exceeds the budget also
gets its own rung. These are planning estimates that can change with runtime builds, model files and retries.
When a model needs multiple rungs, their names gain `-1`, `-2`, etc. in table order. Each starts with the matrix anchor.

The Android table is also written in parts, `matrices/dashboard-tracked-v1-android-<n>.cells`, for the phones that
cannot hold all of its files at once. `devices.<phone>.part_gb` is the room one part may take on that phone, in GB: its
free space with the copies of the other weekly runs gone, less the free-space floor of `schedule.json`. A part is filled
in table order until the next set would take a phone over its `part_gb`; each file counts once, and a file LiteRT-LM
runs on the CPU once more, for the weight cache it writes beside it. A set is never cut: its rows are compared with each
other and run in one session. Each part starts with the session anchor. The schedule names the parts, all of them, as
extra files of a phone in place of the whole table; `check` says when a phone has only some.

## Adding a model
`intake` proposes and writes nothing: it reads the Hub as below on a copy of the list and prints (or writes with
`--out`) which models it would add, change or remove; a person adds a model with `add`. It keeps nothing of its own
between runs. Each run, every
published `.litertlm` file of litert-community and mlboydaisuke is either left out by a rule read anew (last committed
before 2026-12-01, a base in `intake_skip`, a base checkpoint, a retired model, a card that is not a text model's) or
belongs to the base its card names. The models are those a person added plus those bases; each is read from the Hub
again, and a repo whose card names another base is not taken by name. A run ends with exit code 0 only when every
published file that is not left out is in the list by name or content or cannot be read for a lasting reason, every
model a person added was reached by its own reading, no listed LiteRT-LM file was replaced on the Hub during the run,
and the list passes its checks; otherwise it ends with exit code 1, and its proposal is not to be taken as it stands
(the next run starts again from the Hub).

A licence is read without a person only when it is the standard Apache-2.0 or MIT text, no other licence or policy file
stands beside it, and its copyright line names a holder a person has read before (`KNOWN_HOLDERS`). A person's reading
covers the licence and policy files by their hashes; terms written only on a model card are not watched. An answer
belongs to a file's content under any name: a failing record of that content keeps every file with it out of the rows.
A file's answers are not kept by hand: they are what the records in `results/answer-check` say for its content.

`add` searches litert-community and mlboydaisuke, the model's publisher, ggml-org, unsloth, bartowski, lmstudio-community and
mlx-community. It accepts a repo only when its name is the model's name plus a format or bit suffix, so a fine-tune is
not taken for the model. In a GGUF repo it reads a file named as the model, an optional bits word (`-INT4`, `-8bit`),
then `Q4_0`, `Q8_0` or `Q4_K`. Running it again refreshes the files; an answer stays with a file only while its content hash
is the same.

## Making a same-bits file

`gaps` lists the GGUF and MLX files this bench would make: for a model of interest (a `why` other than `pipeline`
alone; `named` is a model a team member asked for by name) whose licence text was read and that `make_skip` does not
name, each set where a LiteRT-LM file is listed and llama.cpp or MLX has none. `make_skip` maps a base repo to the reason,
as text, why no file of it is made. A w4e8 set of a model whose GGUF or MLX file was read with a tied head is left out:
the tied table stores the embedding's width, so such a file would be a w4h8 one. That sign comes from files others
converted, not from the source's config; a model with no such file is tried, and the made file is read like any other.

`gaps --runtime litert-lm` uses the same model and licence rules. It lists a set once when it has no LiteRT-LM file
and a llama.cpp or MLX file whose content has no failing answer check. As in `pick`, it reads the verdicts the list
holds and the newest record of each ref, content, runtime and backend: a check run again after a fix replaces the
earlier verdict once `answer` has taken its record into the list, and a content that fails under any ref or on any
backend is left out. `against` gives the ref chosen by `pick`, trying
llama.cpp first, then MLX, with `against_checked` true; when the list records no pass yet, the first llama.cpp file, else the
first MLX file, with `against_checked` false (a check may have passed on disk and not yet been taken in with `answer`; the LiteRT-LM file can be made meanwhile). A same-bits
row is written only when a file of every runtime of the set passed. Both commands leave out retired models and give
`base_revision`, the base repository's commit as the Hub reported it when `add` last read the repository's
information, or null if the list has no revision yet; it does not establish which snapshot an existing conversion used.

A made file enters the list like any other, through `add` and the answer check.
