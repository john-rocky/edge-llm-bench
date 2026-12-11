# Pair definitions

Copy example.pair.json into pairs/local/ and replace both runtime IDs throughout.
The basis applies to every counted run. Set the serial environment key to the
device identifier. A real-text basis names a prompt file relative to the pair
and its SHA-256. Each capture must record provenance.promptFile and promptSha256.

    ./bench pair check PAIR CAMPAIGN [CAMPAIGN ...] --json check.json
    ./bench pair table PAIR CAMPAIGN [CAMPAIGN ...] --out report
    ./bench pair quote-check draft.md report/provenance.json --claim protocol

Each bits entry declares tensor groups and their source. If model.bits is
absent, supply manifest and manifest_sha256. The JSON manifest contains
model_sha256, groups and source. Its model hash must match the capture.

Each accuracy.arms entry and accuracy.reference takes a path relative to the
pair and the sha256 of that file. The score file contains yardstick (string),
model_sha256, score and n (counts of correct answers and questions).
The arm hash must match model.sha256. The unquantized reference hash must match
accuracy.reference_model_sha256 in the capture. Both arms use the same yardstick
and sample count as the reference. max_loss is measured in correct answers.

MISMATCH means a read value disagrees. UNWITNESSED identifies missing evidence.
N/A marks a check outside the row's kind. A blocked row prints NO NUMBER.
Only an OK row supplies performance values. Synthetic input supports protocol
claims. Use --claim real-text for claims about real text.

An acceptance names slug, arm, file_sha256, audience, expires, reason and
decided_by. It can cover a missing witness for the recorded model and audience.
Use text without numbers except ISO dates. Quote checking verifies the scope
and expiry again. To exclude a foreign runtime, map its ID to a reason in
ignore_runtimes. Copies of a counted capture cannot establish another run.

Team and public rows require distinct sittings and a sitting_tolerance_pct.
For each arm and metric, the range of sitting medians divided by their median
must stay within that percentage. The pooled row uses all counted runs.
