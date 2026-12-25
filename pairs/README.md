# Pair definitions

The pair tool guards against stale, moved or misspelled inputs and leftover reports, with deliberate forgery by the repository owner outside its scope.

Copy example.pair.json into pairs/local/ and replace both runtime IDs throughout.
The basis applies to every counted run. Set the serial environment key to the
device identifier. Records carry only its SHA-256, as device.serialSha256; a
raw device.serial does not count as a witness. A real-text basis names a prompt file relative to the pair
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
Use prose without quantities or ratio words. ISO dates are allowed. Quote checking verifies the scope
and expiry again. To exclude a foreign runtime, map its ID to a reason in
ignore_runtimes. Copies of a counted capture cannot establish another run.

Team and public rows require distinct sittings and a sitting_tolerance_pct.
For each arm and metric, the range of sitting medians divided by their median
must stay within that percentage. The pooled row uses all counted runs.

## Plan before reserving a device

    ./bench pair plan pairs/local/example.pair.json --snapshot snapshot.json --files-dir models
    ./bench pair check pairs/local/example.pair.json CAMPAIGN --plan results/pairs/example/plan.json
    ./bench pair table pairs/local/example.pair.json CAMPAIGN --plan results/pairs/example/plan.json

The default output directory is results/pairs/<id>, where the definition is
<id>.pair.json. Use --out DIR to put all plan outputs together elsewhere.
PLAN.md lists the findings. plan.json binds the exact definition and snapshot
bytes to the resolved engine version, build, binary digest and model digest.
Only an OK plan produces <id>.cells and QUEUE.txt. Run its single line from
the repository root. It calls `./bench pair run-cell-guard PLAN -- ./bench matrix ...`.
The guard verifies the plan, release snapshot, stale mark, registry, queue, cells
and local model bytes again. On refusal it prints the finding and exits 3.
On success it starts the recorded command with the planned serial and supplementary
pins. Each counted record must carry that serial's SHA-256, including when the
serial environment variable has changed since planning.

Android captures take two witnesses from the operator. Set both variables in
front of the QUEUE.txt line:

    BENCH_RESERVATION=2026-12-11T14:00:00Z/2026-12-11T16:00:00Z
    BENCH_ACCURACY_WITNESS=/absolute/path/accuracy.json

BENCH_RESERVATION is the start and end, in UTC, of the time the device is
reserved for this sitting. It must cover every run. The accuracy file is:

    {"reference_model_sha256": "<64 hex>",
     "scores": {"<model sha256>": {"yardstick": "<name>", "score": 2, "n": 3}}}

Give each arm's model an entry that agrees with its score file. The runner stops
at startup on a malformed value. Preflight does not check these variables.
Records captured without them get UNWITNESSED:out-of-band (reservation), or
UNWITNESSED:accuracy-missing and UNWITNESSED:accuracy-limit (accuracy).

Preflight compares the requested basis with the fields each runner can record.
`UNWITNESSED:runner-witness-missing` lists missing fields per runtime in
PLAN.md. Android captures record the model byte count, the serial's SHA-256 and
the first-run flag (true or false); the reservation interval and accuracy come
from the variables below. Prompt-input captures of LiteRT-LM and llama.cpp omit
provenance.promptFile and promptSha256, and LiteRT-LM's also omit the sampler,
chat template and thinking setting. The iOS launcher selects a catalog model
and lacks a binding to the checked local file. Missing fields and a regime the
runner cannot honor stop a plan before queueing.

## Context of a llama-bench arm

llama-bench takes no context size. It sizes its cache per test, so a native
llama.cpp record carries prefill_tokens + decode_tokens (P + D) as
conditions.contextTokens, with conditions.contextTokensBasis naming llama-bench.
For such a record the context check passes when the value is P + D and P + D
fits in basis.context_tokens. Every other record must equal
basis.context_tokens. Preflight fails a basis whose context is smaller than
P + D. The table notes that the llama.cpp arm ran with a P + D cache, and
provenance.json lists the numbers under context_disclosure.

## Warm and cold LiteRT-LM rows

llama-bench is warm: it runs its own warmup before the timed tests, and the
first prompt repetition and the second generation one count (same-pass-rule);
on a computer the middle one of three, from these on.
For a record of five repetitions check and table read them from the raw log; a
record without them keeps its mean, or its only repetition, and check reports
`regime-mixed`. A native
LiteRT-LM row is cold by default: one measured iteration in a fresh process.
With a warm basis, plan adds regime=warm to the LiteRT-LM cpu or gpu row. The
runner then passes --num_iterations=2. Iteration 1 is the warmup. The record
comes from iteration 2, with metrics.coldRun false and
conditions.regime "warm". Iteration 1's rates stay in
conditions.warmupIteration. A launch with another number of iterations keeps
its record, flagged, with no rate. Check requires two BenchmarkInfo blocks in
the log. The LiteRT-LM NPU build has no warm form.

## Noise width

basis.noise is the spread between two runs of the same build on the same
device (A against A):

    "noise": {"decode_pct": 0.5, "prefill_pct": 3,
              "source": "noise/a-vs-a.json", "sha256": "<64 hex>"}

source is relative to the pair. Both numbers must be above zero and the file
must match sha256. Otherwise the row gets UNWITNESSED:noise-unwitnessed.
Team and public rows without noise get UNWITNESSED:noise-missing. Internal
rows may omit it. The table marks an A/B ratio "(within noise)" when its
distance from 1, in percent, is at most that metric's noise. provenance.json
says within_noise true or false for each ratio (null when the row declares no
noise). quote-check refuses a draft
that quotes such a ratio without the mark, or calls that metric faster or
slower, or gives it a percentage. A sentence that names no metric counts for
both. pair new drops basis.noise: measure it again for the new pair.

Use one home for the plan, table, queue, snapshot, diagnostics and drafts.
The default is results/pairs/<id>/. For a custom home, repeat --out DIR on
plan, check, table and watch. Start with an empty or absent directory. To
place captures there too, initialize the home before adding captures. A
non-empty home must have verified ownership for the same physical definition.
fill uses the home containing provenance.json. A bare fill --out or check
--json filename goes in that home. Longer paths must resolve inside it.

Pair locks the home and installs COMPLETE last. Retirement removes only the
verified COMPLETE. Readers reopen the definition and check report digests.
Keep .pair-writes and its .pair-writes.<sha256> hard link with the home. They
bind the marker and generated files to their exact bytes and inodes, including
across an interrupted write. Move an edited output aside before regenerating
it. To migrate from a shared layout, start with a fresh home.

For each arm, --files-dir supplies the directory containing file.name.
Alternatively, set file.path_key to a key in the untracked ops/local-paths.json.
Its value is a file or directory on this machine. The filename itself is the
default key. Model digests are checked by streaming the local files. Set
arm.model_id when the runner needs a catalog or repository ID. The default is
the filename stem. device.platform can name android, ios or mac. A real-text
input must match a canonical matrix task prompt by SHA-256.

A newest-release arm uses its declared build or the platform's registered
default. Its release must also match the maximum witnessed by the pin registry. The upstream snapshot is keyed by the full runtime ID. Each entry has
channel, target_artifact, tag, published_at, artifact_available and fetched_at.
Watch writes releases.snapshot.json in each home. Plan uses that snapshot or
copies the exact bytes of a read-only --snapshot FILE (--upstream FILE is an alias). Use timestamps with a UTC offset. basis.upstream_max_age_h defaults to 24.
The snapshot is evidence only to the extent that its fetcher is trusted.
A missing tag, a future timestamp, an expired fetch, a different runtime
channel or target, or a tag older than the pin is UNWITNESSED. A pending asset keeps the
previous build and marks the plan. A fixed version carries its reason into
the table. An optional reference has what, url_or_id and sha256. Set
arm.reference_sha256 on each arm that claims to reproduce it.

The preflight uses the same tensor-group and score checks as the record gate.
It reads the bound manifest for each model, both arm scores and the reference
score before scheduling work. check and table compare every counted record
with the plan. Team and public rows require an OK plan for this exact
definition within the basis's age limit. The record still has to satisfy the
registry's newest-release, explicit release and binary SHA checks. An archive
name cannot establish its release. For llama.cpp the record witness is the
registered bench binary SHA across input kinds.

provenance.json records relative paths and SHA-256 digests for the counted
record files (including whole JSONL files), raw logs, scores, manifests and
registries used by the gate. Keep these files with the linked definition,
snapshot, plan and table at their recorded locations. Both fill and quote-check
reopen the evidence. Each campaign also records the relative paths and SHA-256
digests of all JSON and JSONL inputs visited by check, including uncounted
inputs. Rechecks follow the campaign path as supplied and compare its current
physical directory with the one recorded. Retargeting an ancestor symlink or
adding, removing or changing a capture gives MISMATCH:evidence-changed and
requires running pair table again. If a report is inside a campaign, its
manifest identifies the generated files to omit from the capture listing.
The same rule covers plans, stale marks, release snapshots,
check results and filled drafts. Other missing evidence gives
UNWITNESSED:evidence-missing. Regenerate older provenance with pair table.
TABLE.md shows witnessed filenames in code spans. Quote the exact filename,
including pipes, spaces, digits or an Android capture prefix, in an inline code span.

## Fill a draft

    ./bench pair fill draft.md results/pairs/example/provenance.json --out filled.md --claim protocol

Write a hole such as `[[pair:example.runtime-a.prefill]]` wherever a value
belongs. Each arm has prefill, decode, version and file. The first arm has
ratio.prefill and ratio.decode, the pooled A/B values in the table. The runtime
ID is literal, including any periods. Provenance stores the pair, arm and metric
separately. For an ambiguous dotted name, use the three-field spelling
`[[pair:example|runtime-a.ratio|decode]]`. Type units such as tok/s after a rate
hole. The ratio already includes x. Use --claim real-text for a real-text row.
The command checks the completed text, the row verdict and the expiry of
each acceptance before replacing the destination. Use --fresh --upstream
snapshot.json to compare newest-release arms again before using the draft.

## Scaffold and watch

    ./bench pair new next --from pairs/local/example.pair.json --arm-file runtime-a=new.gguf,SHA256,BYTES
    ./bench pair watch --pairs-dir pairs/local
    ./bench pair watch pairs/local/example.pair.json --out report

After plan and table, repeat watch with the same inputs. Each up-to-date watch
keeps the completed table available to quote-check and fill. If a plan binds
the snapshot, watch keeps its exact bytes while the release and asset evidence
agree for the newest-release arms and both fetch times are fresh. Entries for
fixed arms and other unused keys can stay in the snapshot. A changed capture makes watch report the
table stale (exit 4). Run plan and table again before quoting or filling.
A malformed definition, replay or report gets a NOTE naming that pair.
Watch continues with the other definitions and exits 4 if any need attention.

new creates pairs/local/next.pair.json, clears model-specific evidence and
decisions, and lists the missing manifests, scores and owner settings. Supply
an --arm-file entry for each model file that changes. Existing definitions are
preserved.

watch uses the release-watch GitHub request with a 30-second timeout and releases output locks before fetching. Source builds follow published
stable releases. Set an arm's channel to "nightly" to include rc, dev and
nightly tags. Publication time selects the release, with numeric tag order
breaking ties. Apple binary targets require the platform xcframework. The
llama.cpp binary channel checks the exact asset for the platform and build
variant. Normal b-builds may carry GitHub's prerelease flag.

For offline use, save an object with fetched_at and releases (the GitHub
release array) in DIR/<runtime>.json, then pass --offline DIR. Preserve
fetch_host and fetch_command from the original fetch when available. Use the
fetch timestamp with its UTC offset. Watch reads each release source once per invocation and selects releases for each
pair independently. A failed read preserves the affected snapshot and retires
that pair's approval. Live observations record the fetcher's
host and command. Offline replay records its own host and command separately. --files-dir and --pins work as in plan. A retake
uses the new registered build of the same variant.

Exit 0 means up-to-date or held. A held definition also needs
reservation_held_until, an unexpired ISO timestamp with a UTC offset. A missing
or expired reservation needs attention (exit 4). Exit 3 means a retake passed plan and the
queue command is ready. Exit 4 means action is needed. Wait for the named
asset, register the named build, arrange iOS signing, restore the upstream
reader, or supply the evidence in PLAN.md. STALE.json records the version
shown and the release seen. Team and public output resumes when the counted
records witness the new version. Internal output carries a stale mark.
plan refuses a superseded pin even when an earlier snapshot still looks fresh.
watch verifies existing cells and queue contents and runs the current
preflight before retaining a runnable queue. Attention and held states retire
previous approvals. Table and draft writes share the per-pair watch lock.
