# Fixed inputs for the program tests

The samples use public data from `b178838af` and small examples made for the tests.
The Windows build pin matches the build in the sample table. The Linux registry and
the two tables in `scripts/data` keep only the fields needed for these lookups.
Run the test scripts individually as in
`.github/tests.tsv`. Each driver calls `frozen_records.checkout()` before importing the programs.
Their paths relative to `__file__`, caches filled during import and subprocesses then all refer to
the same temporary directory. The programs under test always come from the working tree.

* The 24 December M4 Max chat and 1K text and 27 December iPhone 18 Pro captures (list tag `A`) include paired
  runtimes, different prompt clocks and an order that needs words on the card. The summary is a
  separate cut of the stored CSV. The two sides can still disagree if a reader changes.
* `first-pass.csv` holds a 20 December S26 pass. `leads.csv` contains the S26 comparisons behind
  the 23 December trials. `windows.csv.gz` holds the 24 December Qwen3 0.6B launches of both builds.
  The Swift TSV keeps the release order and times of the 28 December trial.
* The lists, lookups, limits and settings retain the entries used here. Some empty tables need
  only a header. The schedule includes an ordinary run and two alternating sampler lines.
  The sample keeps public organization and campaign names. Keep references on
  both sides of a lookup in sync when changing a sample.
* `apple-rows.json` has small examples for the clocks and file labels in `test_record_truth.py`.
  The MLX and ONNX names refer to the sample file table and recipe.
* Paths below `records/` mirror the temporary checkout. Read a compressed file with `gzip -cd`.
  `captures.json.gz` maps paths below `results/raw/` to arrays of records. Each becomes one
  JSON object per line, including the single-object files.

Changes to current measurements alone do not require a new sample. Run `python scripts/records_fit.py`
for discrepancies in those files.
