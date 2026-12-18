# The model list

`models/tracked-models.json` is the one list of the models this bench follows: why each is there, its file for
each runtime, how many bits each weight group of that file is stored at, whether the file answers, and which device
cannot hold it. Tables that measure these models are generated from it. No speed is stored in it.

```bash
python3 scripts/model_list.py check                                   # also in CI
python3 scripts/model_list.py counts
python3 scripts/model_list.py add ORG/NAME --why pipeline             # find files, read bits, read the licence
python3 scripts/model_list.py licence ORG/NAME --note "what the text allows"
python3 scripts/model_list.py answer ORG/REPO/FILE pass --on DEVICE --record PATH
python3 scripts/model_list.py write                                   # regenerate the tables and the catalog
python3 scripts/model_bits.py --compare FILE_A FILE_B                 # two files, group by group
```

## Why a separate set of same-bits rows

The rows of `matrices/dashboard-text-v1.cells` run each runtime's published file as it is. Their recipes differ, and
each row says so. Such a row shows what a user of that file gets. It does not show how two runtimes compare, because
one may read fewer bytes per token than the other.

A same-bits set answers the second question. In a set, every runtime's file stores every weight group of the text
decoder at the same width:

| Set | Every group stored at | LiteRT-LM | llama.cpp | MLX |
|---|---|---|---|---|
| `w4` | 4 bits | INT4, blockwise or per channel | `Q4_0` in every tensor | 4-bit |
| `w8` | 8 bits | INT8, per channel | `Q8_0` | 8-bit |

The groups are the token embedding, the output head, a per-layer embedding table where there is one, and the rest of
the decoder. A group counts as stored at one width when at least 98% of its weights are. Average bits per weight with
scales and zero points still differ a little inside a set (INT8 per channel is about 8.01, `Q8_0` is 8.5), so
`models/file-bits.json` keeps that number too.

Bits are read from the file's own headers. A name is not enough: several `Q4_0` GGUF files on the Hub keep the
embedding at 6 bits and some layers at 5, and an MLX "4bit" folder can hold modules at 8.

## Fields of one model

| Field | Meaning |
|---|---|
| `id`, `name`, `base`, `released`, `params_b`, `added` | the model's own Hub repo, the date that repo was created, the date it entered this list |
| `why` | `core`, `weekly-v1`, `aa-phone` and `aa-desktop` (on the Artificial Analysis phone or desktop page), `pipeline` (a conversion that passed its checks) |
| `licence` | the Hub tag, the licence file and its hash, and either `read` (the date its text was read; a standard Apache-2.0 or MIT text is recognized, any other text waits for a person) or `declared` (the publisher names Apache-2.0 or MIT on its own card and ships no file: enough to measure files others published, not to make or host one) |
| `files` | per file: runtime, repo, file, revision, content hash, size, the set it belongs to, and `answer` |
| `files[].answer` | pass or fail, the device, the date and the record of `scripts/answer_check.py` (four short questions, whole answers kept) |
| `sets` | per set and runtime: the files in it, or `missing` with the reason and the nearest files |
| `skip` | devices that do not run this model, each with its reason |
| `thinking` | the `enable_thinking` value passed to llama.cpp's template; null passes nothing |
| `weekly_ids` | model ids the weekly tables use that are not in a tracked file's repo |
| `rows_in` | the hand-written table that already holds this model's same-bits rows; none are generated |

## When a row is written

A set's rows go into `matrices/dashboard-tracked-v1-<platform>.cells` when all of these hold:

1. every runtime has a file at the same bits;
2. one file per runtime passed the answer check;
3. the licence was read, or is a declared Apache-2.0 or MIT;
4. the device holds the largest file (`devices` in the list gives each limit and where it comes from).

Otherwise the table carries one comment line with the reason. The Mac yardstick and the iPhone app take the new ids
from `models/extra-catalog.json` (`BENCH_EXTRA_CATALOG`), so a new model needs no new app build unless its
architecture does.

## Adding a model

`intake` reads the Hub: every text-generation model whose `.litertlm` file was published on litert-community or
mlboydaisuke since the last intake, and that is not in the list, goes through `add`. Publishing a conversion is
therefore the only step that puts it here. A model whose set is not complete enters with the reason.
A base checkpoint is left out (it has no chat to check), and so is a model named in `intake_skip`, with its reason.

`add` searches litert-community (then mlboydaisuke), the model's publisher, ggml-org, unsloth, bartowski, lmstudio-community and
mlx-community. It accepts a repo only when its name is the model's name plus a format or bit suffix, so a fine-tune is
not taken for the model. Running it again refreshes the files; an answer stays with a file only while its content hash
is the same.
