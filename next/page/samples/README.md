# Bench views for contracts 1, 2 and 3

All measurements are invented. Use these expected results to check the rendered page against its input. Where Newest and Fastest are offered, look for the release and date under each value. In Same day, look for the date once at the head of the line. Dates are Dec 27 unless specified. To see the marks, distances and changes that are named below, first put `"orders": true` at the top level of a sample. Without it the page shows numbers and their conditions alone. A missing runtime entry gets the page's dash and words. A present cell with a missing result gets its own explanation.

## Contract 1

| Input | Newest | Fastest | Same day |
| --- | --- | --- | --- |
| `01-night.json` | GPU Text has five runtimes and three models with 4 and 8 bit lines. Qwen3-4B at 4 bit shows MLX **100** after rounding and llama.cpp **376** for First token. | Same numbers. Switch between GPU and CPU and between Text and Chat. CPU Text includes **2,340** ms. | Same results across both processors and both tasks, with Dec 27 at each line head. |
| `02-releases.json` | MLX 2.1 shows 33.5, with both releases in details. | MLX 2.0 shows 41.2, Dec 23 and “older release”. The details mark moves to number 2. | Back to 33.5 and number 1. |
| `03-days.json` | MLX 32.0 on Dec 27 and llama.cpp 38.0 on Dec 23. | Both values and their different dates remain. | MLX 32.0 and “Not measured that day.” for llama.cpp. Both records remain in details. |
| `04-groups.json` | Three runtimes for 4 bit. Only MLX 37.0 and llama.cpp 39.0 for “4 bit, groups of 128”. | Same values. LiteRT-LM has a dash in the grouped row. | Same values. Both conditions have their own lines. |
| `05-runtime.json` | One Quartz Next column, release 0.1, value 7.83. | The same single record is marked in details. | Quartz Next still shows 7.83. |
| `06-extra.json` | 57.0 with power_mode, sensors and observer in details. | 57.0 and the nested battery percentage 83 and core temperatures in details. | 57.0 with the full observer text through “End of observations.” |
| `07-reasons.json` | Qwen3-4B shows 38.0 and 42.0. Reed 1B has only “The file did not load.” and “The run stopped before the first token.” | The same two explanations remain, one wildcard and one per view. | Reed 1B still has both sentences and no numbers in details. |
| `08-measures.json` | First token shows 410 and 525 ms for Qwen3-4B. Sorting MLX puts Reed 1B's 185 first. | Same first-token values. Energy shows 1.20 J and “No energy reading.” for Qwen3-4B. | Same results. Reed 1B has both energy readings, 0.72 and 0.61. |
| `09-best.json` | Both 42.0 values on the first line are green and bold, 37.0 is plain. | Both highlights remain. The second line has none, even at 92.0. | The same two marks and a completely unmarked second line. |
| `10-estimate.json` | Dec 31, 2025 under both values, “estimate” beside 17.5 and “warm phone” beside 16.0. | Same annotations with the estimated range 7.25–28.0 in details. | The 2025 date appears once. Both annotations remain visible. |
| `11-large.py` | One machine, 400 rows, eight runtimes. Finch 001 starts at 31.0 and 21.0 for Engine 1. | Same records across 200 models. | Same 400 rows with dates at the heads. Find Finch 200 to see the last two. |
| `12-text.json` | 12.3 and the literal model name `光 "mini" <試作> & 'test'`. | 12.3 with the full Japanese file name through `final.bin` and literal tags in details. | Same text. Copying the command preserves Japanese, quotes, angle brackets and ampersand. |
| `12-withheld.json` | 1 of 2 rows left out. Qwen3-4B at 4 bit has the sentence dated Dec 28. | Both rows have numbers and Details. | 1 of 3 rows left out. Qwen3-4B at 8 bit has the sentence dated Dec 31, 2025, between the two measured lines. |

From the repository’s next/ directory, run `nice -n 10 python3 page/samples/11-large.py > view.json` to produce sample 11. The program reads sample 5 beside it. Run `nice -n 10 python3 page/contract.py view.json` to check a file and `nice -n 10 python3 -m unittest page.test_contract` for the suite.

## Contract 2

**13-all.json** — Select All for both Machine and Processor. Text has three groups in list order, Studio workstation GPU, Studio workstation CPU and Pocket P5 GPU. Sorting by llama.cpp moves Reed 1B above Qwen3-4B within each group. The trap is Slate S2. Its only result is Qwen3-4B on CPU under Chat. No empty Slate heading belongs under Text.

**14-compare.json** — MLX at 40.0 on Qwen3-4B turns green only for MLX and llama.cpp. Quartz Next at 70.0 on Reed 1B has both a line mark and a pair mark. The trap is that llama.cpp and Quartz Next each have numbers, yet share no row. Their comparison draws no table and names it as one with nothing to compare. Lark_2.0B has two numbers for MLX and llama.cpp, empty `best_in` objects and an explanation under Not compared.

**15-history.json** — Fastest shows MLX number 2 at 41.0 while its six long release names end at number 1 on the right. Quartz Next has two points in the same row. The trap is First token. It skips number 3 and leaves five MLX points. Reed 1B has only one point, so it gets no chart. Its null day goes with an explanation in Same day.

**16-changes.json** — Studio workstation starts with one slower and two faster results. The 400 to 360 ms change is faster because lower is better. Check 0.4%, 9.96% and 10% around the display threshold. The trap is the second machine. All adds Pocket P5's 143% gain and 12.5% drop, and either button should open its row.

**17-draft.json** — Compare 4 bit with 4 bit plus a draft. Number 3 links Finch Mini, shows `most 5`, counts two sources, and includes unit, system, program and the unfamiliar `fan_profile`. Only draft came from a name. Number 1 has no such attribution, and number 4 has a text draft. The trap is the fastest-looking kernels condition. Its `listed` flag is false, so it says “not compared”.

**18-left.json** — Thirty exclusions include ten fully specified lines, five for Slate S2 with no rows and five with only what and why. The first choices match 20 lines, or 15 when finding Qwen. The trap is the final line, where `<b>test</b>` and `</li>` must appear literally.

**19-old.json** — Only the version differs from sample 14, and the page draws both alike. The trap is that the form check of contract 1 does not look at the newer fields.

**11-large.py 2** — Run `nice -n 10 python3 page/samples/11-large.py 2 > view.json`. The 1,500 rows have four runtimes and two releases per cell, 12,000 numbers, five comparison choices, 200 changes and 3,000 exclusions. The first comparison uses `best`. Only the four named pairs use `best_in`. The final row is an unlisted draft configuration.

## Contract 3

**20-overview.json** — Run `nice -n 10 python3 page/samples/20-overview.py > page/samples/20-overview.json` to regenerate it. Start with All, Text and the pair Decode and Prompt. Pocket P5 GPU has seven visible lines, five with both runtimes. Pocket P5 CPU has eight, with 8, 8, 3 and 3 numbers. Studio workstation GPU has thirteen, with 13, 12, 11, 4, 2 and 2. Kite K2 NPU has two, both LiteRT-LM. The first thirteen visible lines contain 60 values. Three more GPU lines on Pocket and six on Studio are folded under two unlisted conditions. Chat has just two CPU lines. The trap is Swift Run on Pocket CPU. It has an empty cell and belongs in “No numbers here”. Of the 93 numbers across both tasks, 31 have annotations. Only Prompt gets a star for number 3.

**21-folded.json** — In Newest, Studio shows Qwen3-4B with two more lines folded. Pocket P5 has only a heading and a fold button. Reed 1B appears only in the folded lines, under a 130-character condition label. The trap is llama.cpp on Studio. Its only record is on a folded line. Fastest also brings back the listed Lark_2.0B line with MLX at 40.1.

**22-why.json** — For Qwen3-4B, llama.cpp gives one sentence for both measures and Quartz Next gives one for each. Reed 1B gets the MLX sentence from `*` alone. The trap is its Quartz Next cell. Decode uses the specific timeout sentence and Prompt falls back to the wildcard object. Lark_2.0B omits llama.cpp entirely, so its dashes use the page's missing text.

**23-days.json** — Qwen3-4B switches from Dec 27 with 2 of 3 runtimes to Dec 31, 2025 with 3 of 3. The trap is the other two rows. Reed 1B has only the recent day and Lark_2.0B only the baseline day. Neither should borrow the other view's date.

**24-ranges.json** — MLX has “up to 12.3” for Decode and “from 398” for Prompt. Both llama.cpp ranges are closed. The trap is the estimate star, which belongs only to Decode. In the first record check the path as plain text, the null command, the null under `cache.limits`, the full 700-character report with quotes, `<` and `&`, and the two `words` before the note.

**25-measures.json** — Text uses three of twelve measures. MLX has Decode and Prompt while llama.cpp has Decode and First token. The trap is “Load and first token”. It stays available with just First token because Load has no numbers. Chat offers only Energy.

**26-differs.json** — Open the four differences. The first names every reference. The second has just text, the third a row without a runtime, and the last names Fastest even in Newest. The trap is the second entry's literal `<b>` and `</li>` tags.

**27-links.json** — Two ways to other pages stand at the right of the head, before the button of the theme, in the order of the file. The second one's name has `<` and `>` in it, the first one's address an `&`.

**28-between.json** — Peak memory is a measure by which two runtimes are not compared. Its number stands in the line as any other one and never has a mark of the best.

**29-unlisted-runtime.json** — No list names the second runtime. Its 41 stands in the line without a mark and the line still says 1 of 1 runtimes. Of the two notes at the foot only the first title is a link: the address of the second does not begin with https.

**30-distance.json** — Three runtimes, two entries in Compare. With all runtimes the first line is at −20% beside llama.cpp in both measures, and the 8 bit line at −52%, beside a number of the 4 bit line (`llama.cpp 125, 4 bit`). With LiteRT-LM and MLX the first line is at +25% and +60%. Memory has no distance, and neither has the trial setting.

**31-unordered.json** — Sample 30, and one of the two shown numbers of MLX is of a build without a release number. The page has no change to tell, so the sentence stands at its foot.

**32-variant.json** — Sample 30, and a change of another build of llama.cpp: 50.0 (b6) → 54.0 (b7), 8.0% faster. The place shows 125 of the usual build, so the line of the change ends with `not the number shown`.

**33-table-note.json** — Sample 30 on a phone. The second note belongs to the tables of phones while the view lays different days side by side: its text is the first line of the table, not a note at the foot.

**34-first-reply.json** — First replies stand under the usual line of their model (`under`). Qwen3-4B has both, so its first reply is folded, but not for First token, which its usual line does not have. Qwen3-1.7B has no usual line, and the one of Qwen3-0.6B has a number only in Fastest: until then the first reply stands in sight.

**35-head-words.json** — Sample 30 with words that a reader has to see without opening anything (`head`). The head of the table says each once, after a letter; the letter stands at every number that the word belongs to. The best number also says that other programs ran beside the one next to it: the same letter, with the name LiteRT-LM.

**36-details-words.json** — Sample 35 with words that stand in the title of a number and in the opened line alone (`details`), and with one that names two runtimes after "; ": where LiteRT-LM is compared with MLX, the part about llama.cpp is left out everywhere.

**37-estimate-outside.json** — Sample 24 with an estimate of 11.94 beside a range from 12 to 12.3. An estimate is worked out in another way than the launches whose lowest and highest stand beside it, so it may lie a little outside. A timed value may not.

**38-short-words.json** — Sample 35 with two words that the head says in a short form (`short`): how far apart two numbers count as the same, and that another runtime was faster with another public setup, which begins with its label as the text does. Two texts with one short form share its letter; the whole texts stand in the titles and in the opened line.

**39-two-compared.json** — Sample 30 with a second pair in Compare. With LiteRT-LM and MLX the head says MLX's right answers beside LiteRT-LM's, with all runtimes beside llama.cpp's, which has the most; the note about a better number of llama.cpp goes where llama.cpp is not compared. LiteRT-LM and llama.cpp have no distance here, and the place says why not. "Left out" opens one line that holds no launch, so its button has no number.

**41-new-releases.json** — In Newest, Studio GPU shows llama.cpp b10 for Prompt on Finch. Reed is folded but counts, so the note says 1 of 2 even after a search. MLX Swift 0.33.1 has one row. In Fastest decode that row also shows MLX py 0.33.0, and no row shows b10. Book has two notes in Newest and none in Fastest decode. Its regular runs moved from b9 to b10 on GPU on Jan 1 and to b9 on CPU on Jan 2, with no previous CPU release recorded. `NewReleases.test_sample` in `tests/test_for_page.py` supplies those moves and checks all five entries.

**11-large.py 3** — Run `nice -n 10 python3 page/samples/11-large.py 3 > view.json`. Each of 12,000 numbers has three of 110 measures. The phase varies by row. The 1,500 rows use 30 tasks and 70 conditions, 60 unlisted. There are five comparisons, 200 changes and 3,000 exclusions. The trap is the first cell, where a measure-specific explanation coexists with a general fallback. The first record also has a local source and no command.

## Broken files

Each input below must produce exactly the one line shown, with zero-based list positions.

| File in `broken/` | Expected diagnostic |
| --- | --- |
| `01-duplicate.json` | `models[1]: duplicate id qwen3-4b, first listed at models[0]` |
| `02-orphan.json` | `numbers[2]: no cell names this number in all` |
| `03-runtime.json` | `rows[0] (qwen3-4b, 4bit), runtime quartz-next.all[0]: number 1 belongs to runtime mlx` |
| `04-order.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx.all[1]: number 1 is newer than the preceding number, put newest first` |
| `05-day.json` | `rows[0] (qwen3-4b, 4bit), runtime llama-cpp, view day: decode_tps names number 2 from 2026-12-23, but the row's day is 2026-12-27` |
| `06-value.json` | `rows[0] (qwen3-4b, 4bit), runtime llama-cpp, view fastest: energy_j names number 2, which has no value for it` |
| `07-gap.json` | `rows[0] (qwen3-4b, 4bit), runtime quartz-next, view newest: decode_tps has neither a shown number nor a reason in why` |
| `08-range.json` | `numbers[1].values.decode_tps: v lies outside the range from low to high` |
| `09-compares.json` | `compares: expected a list` |
| `10-compare-entry.json` | `compares[0]: expected an object` |
| `11-compare-id.json` | `compares[1]: id must be a nonempty string` |
| `12-compare-duplicate.json` | `compares[1]: duplicate id all, first listed at compares[0]` |
| `13-compare-label.json` | `compares[1].label: expected nonempty text` |
| `14-compare-first.json` | `compares[0].runtimes: the first comparison must name no runtimes` |
| `15-compare-size.json` | `compares[1].runtimes: expected a list of at least two runtimes` |
| `16-compare-runtime.json` | `compares[1].runtimes[0]: missing is not listed in runtimes` |
| `17-compare-repeat.json` | `compares[1].runtimes[1]: mlx is listed twice` |
| `18-best-in.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx.best_in: expected an object` |
| `19-best-compare.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx.best_in.missing: missing is not listed in compares` |
| `20-best-first.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx.best_in.all: use best for the first comparison` |
| `21-best-runtime.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx.best_in.other: comparison does not include runtime mlx` |
| `22-best-views.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx.best_in.pair: expected an object` |
| `23-best-view.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx, view missing.best_in.pair: missing is not listed in views` |
| `24-best-list.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx, view newest.best_in.pair: expected a list` |
| `25-best-measure.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx, view newest.best_in.pair[0]: missing is not listed in measures` |
| `26-best-repeat.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx, view newest.best_in.pair[1]: decode_tps is listed twice` |
| `27-best-unshown.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx, view newest.best_in.pair[0]: ttft_ms has no shown number` |
| `28-history.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx.history: expected a list` |
| `29-history-integer.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx.history[0]: expected an integer number id` |
| `30-history-outside.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx.history[0]: number 2 is outside all` |
| `31-history-repeat.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx.history[1]: number 1 is listed twice` |
| `32-history-order.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx.history[1]: number 1 is newer than the preceding number, put newest first` |
| `33-history-release.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx.history[1]: release 2.6 is listed twice` |
| `34-open.json` | `rows[0] (qwen3-4b, 4bit).open: expected an object` |
| `35-open-view.json` | `rows[0] (qwen3-4b, 4bit).open.missing: missing is not listed in views` |
| `36-open-list.json` | `rows[0] (qwen3-4b, 4bit).open.newest: expected a list` |
| `37-open-text.json` | `rows[0] (qwen3-4b, 4bit).open.newest[0]: expected nonempty text` |
| `38-no-day.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx, view newest.show: cannot show numbers without a row day` |
| `39-changes.json` | `changes: expected a list` |
| `40-change-entry.json` | `changes[0]: expected an object` |
| `41-change-row.json` | `changes[0].row: missing is not listed in rows` |
| `42-change-runtime.json` | `changes[0].runtime: missing is not listed in runtimes` |
| `43-change-cell.json` | `changes[0].runtime: row r1 has no cell for llama-cpp` |
| `44-change-measure.json` | `changes[0].measure: missing is not listed in measures` |
| `45-change-integer.json` | `changes[0].from: expected an integer number id` |
| `46-change-from.json` | `changes[0].from: number 3 is outside the cell's all` |
| `47-change-to.json` | `changes[0].to: number 3 is outside the cell's all` |
| `48-change-way.json` | `changes[0].way: expected slower or faster` |
| `49-change-percent.json` | `changes[0].percent: expected a finite number above zero` |
| `50-change-from-value.json` | `changes[0].from: number 2 has no value for ttft_ms` |
| `51-change-to-value.json` | `changes[0].to: number 1 has no value for ttft_ms` |
| `52-listed.json` | `conditions[0].listed: expected true or false` |
| `53-title.json` | `title: expected text` |
| `54-legend.json` | `legend: expected text` |
| `55-left-machine.json` | `left_out[0].machine: missing is not listed in machines` |
| `56-left-processor.json` | `left_out[0].processor: missing is not listed in processors` |
| `57-left-task.json` | `left_out[0].task: missing is not listed in tasks` |
| `58-left-model.json` | `left_out[0].model: missing is not listed in models` |
| `59-left-launches.json` | `left_out[0].launches: expected a nonnegative integer` |
| `60-draft.json` | `numbers[1].draft: expected text, an object or null` |
| `61-draft-name.json` | `numbers[1].draft.name: expected text` |
| `62-draft-link.json` | `numbers[1].draft.link: expected an HTTPS URL or an empty string` |
| `63-sources.json` | `numbers[1].sources: expected a list` |
| `64-sources-link.json` | `numbers[1].sources[0]: expected an HTTPS URL` |
| `65-known.json` | `numbers[1].known: expected an object` |
| `66-known-text.json` | `numbers[1].known.draft: expected nonempty text` |
| `67-together.json` | `together: expected a list` |
| `68-together-entry.json` | `together[0]: expected an object` |
| `69-together-id.json` | `together[0]: id must be a nonempty string` |
| `70-together-duplicate.json` | `together[1]: duplicate id speed, first listed at together[0]` |
| `71-together-collision.json` | `together[0].id: decode_tps is already a measure id` |
| `72-together-label.json` | `together[0].label: expected nonempty text` |
| `73-together-list.json` | `together[0].measures: expected a list of at least two measures` |
| `74-together-size.json` | `together[0].measures: expected a list of at least two measures` |
| `75-together-measure.json` | `together[0].measures[1]: missing is not listed in measures` |
| `76-together-repeat.json` | `together[0].measures[1]: decode_tps is listed twice` |
| `77-differs.json` | `differs: expected a list` |
| `78-differs-entry.json` | `differs[0]: expected an object` |
| `79-differs-text.json` | `differs[0].text: expected nonempty text` |
| `80-differs-row.json` | `differs[0].row: missing is not listed in rows` |
| `81-differs-runtime.json` | `differs[0].runtime: missing is not listed in runtimes` |
| `82-differs-measure.json` | `differs[0].measure: missing is not listed in measures` |
| `83-differs-view.json` | `differs[0].view: missing is not listed in views` |
| `84-differs-cell.json` | `differs[0].runtime: row r1 has no cell for llama-cpp` |
| `85-day-form.json` | `rows[0] (qwen3-4b, 4bit).day: expected a real date in YYYY-MM-DD form` |
| `86-day-view.json` | `rows[0] (qwen3-4b, 4bit).day.missing: missing is not listed in views` |
| `87-day-ordinary.json` | `rows[0] (qwen3-4b, 4bit).day.newest: newest is not a one_day view` |
| `88-day-date.json` | `rows[0] (qwen3-4b, 4bit).day.newest: expected a real date in YYYY-MM-DD form` |
| `89-day-absent.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx, view newest.show: cannot show numbers without a row day` |
| `90-day-mismatch.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx, view newest: decode_tps names number 1 from 2026-12-27, but the row's day is 2026-12-26` |
| `91-coverage.json` | `rows[0] (qwen3-4b, 4bit).coverage: expected an object` |
| `92-coverage-view.json` | `rows[0] (qwen3-4b, 4bit).coverage.missing: missing is not listed in views` |
| `93-coverage-ordinary.json` | `rows[0] (qwen3-4b, 4bit).coverage.newest: newest is not a one_day view` |
| `94-coverage-list.json` | `rows[0] (qwen3-4b, 4bit).coverage.newest: expected a list of two counts` |
| `95-coverage-size.json` | `rows[0] (qwen3-4b, 4bit).coverage.newest: expected a list of two counts` |
| `96-coverage-integer.json` | `rows[0] (qwen3-4b, 4bit).coverage.newest: expected two nonnegative integers` |
| `97-coverage-negative.json` | `rows[0] (qwen3-4b, 4bit).coverage.newest: expected two nonnegative integers` |
| `98-coverage-order.json` | `rows[0] (qwen3-4b, 4bit).coverage.newest: the first count exceeds the second` |
| `99-why-form.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx.why.newest: expected a nonempty explanation` |
| `100-why-measure.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx.why.newest.missing: missing is not listed in measures` |
| `101-why-text.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx.why.newest.decode_tps: expected a nonempty explanation` |
| `102-why-fallback.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx.why.*.decode_tps: expected a nonempty explanation` |
| `103-why-gap.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx, view newest: prefill_tps has neither a shown number nor a reason in why` |
| `105-range-lower.json` | `numbers[1].values.decode_tps: v lies outside the range from low to high` |
| `106-range-upper.json` | `numbers[1].values.decode_tps: v lies outside the range from low to high` |
| `107-number-source.json` | `numbers[1].source: expected nonempty text` |
| `108-left-source.json` | `left_out[0].source: expected nonempty text` |
| `109-command.json` | `numbers[1].command: expected text` |
| `110-words.json` | `numbers[1].words: expected a list` |
| `111-words-text.json` | `numbers[1].words[1]: expected nonempty text` |
| `112-links.json` | `links: expected a list` |
| `113-links-label.json` | `links[0].label: expected nonempty text` |
| `114-links-address.json` | `links[0].link: expected an HTTPS URL` |
| `115-measure-between.json` | `measures[1]: between must be true or false` |
| `117-runtime-listed.json` | `runtimes[1].listed: expected true or false` |
| `118-unlisted-runtime-best.json` | `rows[0] (qwen3-4b, 4bit), runtime new-engine: a runtime that is compared with nothing has a best number` |
| `119-distance-percent.json` | `rows[0] (qwen3-4b, 4bit).gap.all.newest.decode_tps: the two numbers give -20, not -12.5` |
| `120-distance-own.json` | `rows[0] (qwen3-4b, 4bit).gap.all.newest.decode_tps: number 1 is of no other runtime of this comparison` |
| `121-distance-line.json` | `rows[0] (qwen3-4b, 4bit).gap.all.newest.decode_tps: number 6 stands in no line that this one is compared with` |
| `122-distance-missing.json` | `rows[1] (qwen3-4b, 8bit).gap.all.newest.ttft_ms: litert-lm shows no number here` |
| `123-distance-between.json` | `rows[0] (qwen3-4b, 4bit).gap.all.newest.peak_mb: this measure has no order between two runtimes` |
| `124-distance-trial.json` | `rows[2] (qwen3-4b, trial).gap.all.newest.decode_tps: a distance where nothing is compared` |
| `125-runtime-star.json` | `runtimes[3]: id * is reserved for sorting by the distance` |
| `126-unordered-count.json` | `unordered[0]: numbers and of must be whole numbers, numbers above 0 and not above of` |
| `127-unordered-twice.json` | `unordered[1].runtime: mlx is listed twice` |
| `128-change-variant.json` | `changes[0].variant: expected nonempty text` |
| `129-change-shown.json` | `changes[0].shown: expected true or false` |
| `130-note-table.json` | `notes[1].table: expected kind, a list of texts, and one_day, true or false, or machine, a list of texts, with or without these` |
| `131-under-nothing.json` | `conditions[1].under: expected the id of another condition, one without under` |
| `132-under-twice.json` | `conditions[2].under: expected the id of another condition, one without under` |
| `133-head-form.json` | `rows[0] (qwen3-4b, 4bit), runtime llama.cpp.beside.newest[0].head: expected true or false` |
| `134-word-measure.json` | `rows[0] (qwen3-4b, 4bit), runtime litert-lm.beside.newest[0].measure: expected a nonempty string id from measures` |
| `135-details-form.json` | `rows[2] (qwen3-4b, trial), runtime litert-lm.beside.newest[0].details: expected true or false` |
| `136-two-places.json` | `rows[2] (qwen3-4b, trial), runtime litert-lm.beside.newest[0].details: a word stands in the head or in the details, not in both` |
| `137-estimate-ends.json` | `numbers[1].values.decode_tps: low is greater than high` |
| `138-short-alone.json` | `rows[0] (qwen3-4b, 4bit), runtime litert-lm.beside.newest[3].short: only a word of the head has a short form` |
| `139-short-unnamed.json` | `rows[0] (qwen3-4b, 4bit), runtime litert-lm.beside.newest[4].short: expected to begin with MLX: , as the text does` |
| `140-refused-empty.json` | `rows[0] (qwen3-4b, 4bit).refused.litert-lm~llama.cpp.newest.decode_tps: expected at least one reason` |
| `141-refused-distance.json` | `rows[0] (qwen3-4b, 4bit).refused.all.newest.decode_tps: a distance stands here already` |
| `142-beside-first.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx.beside_in.all: use beside for the first comparison` |
| `143-beside-runtime.json` | `rows[0] (qwen3-4b, 4bit), runtime llama.cpp.beside_in.litert-lm~mlx: comparison does not include runtime llama.cpp` |
| `144-refused-twice.json` | `rows[0] (qwen3-4b, 4bit).refused.litert-lm~llama.cpp.newest.decode_tps[1]: said twice` |
| `145-refused-no-order.json` | `rows[0] (qwen3-4b, 4bit).refused.litert-lm~llama.cpp.newest.peak_mb: peak_mb has no order between two runtimes` |
| `146-beside-twice.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx.beside_in.litert-lm~mlx.newest[1]: said twice` |
| `116-best-between.json` | `rows[0] (qwen3-4b, 4bit), runtime mlx, view newest.best[1]: peak_mb has no order between two runtimes` |

## How page/contract.py validates view.json

- The example omits numbers 15 and 31. A complete file needs both. The command also checks for duplicate JSON keys because ordinary decoding loses the earlier entry.
- All versions require an integer contract, `made.at` with time zone, nonblank `made.source`, eight nonempty catalogs with ids and labels, `rows` and `numbers`. Measures need a text unit and `better`. The optional `digits` uses the JavaScript `toFixed` range of 0 to 100.
- Require row ids and all five dimensions, a cells object and `all` in each cell, even if empty. A view-specific or wildcard explanation covers missing measures. A shown measure can coexist with a reason for another. Reserve `*` for the fallback in `why`.
- A number needs runtime, release, day and at least one measured value. Require finite nonnegative values. A supplied interval needs both keys and must contain the value. Contract 3 lets either end be null, with at least one numeric end. Days are real calendar dates in YYYY-MM-DD form. Number keys use the decimal spelling of integer references. A number may be referenced in several cells but only once per `all`.
- Contract 1 retains newest-first `all`, requires row dates with one-day views and ignores the added fields. Contract 2 accepts any display order for `all`. A missing or null row day allows only explanations in one-day views. In `history`, use at most one number per release, in descending day order. Same-day ties follow the writer's order.
- In contracts 2 and 3, an empty `compares` offers no choices. Its first entry can omit `runtimes` or supply an empty list. Each later entry names exactly two distinct runtimes. Marks require shown measures and can appear alongside an `open` explanation. The checker verifies the magnitude of each percentage change against the two values, allowing for rounding. It does not derive rankings from prose, recompute winners or infer the direction of a change.
- Interpret `title` and `legend` as text, `listed` as a boolean and `launches` as a nonnegative integer. Only machine, processor, task and model are optional filters on an exclusion. Their ids may have no rows.
- A draft can be null, text or an object with a nonblank name and optional link. Other draft properties pass through. In all versions, individual `source` fields accept any nonblank text. Optional `link` fields still accept HTTPS or an empty string. Each entry of `sources` must be an HTTPS URL. Treat `known` as a map to nonblank text, with no closed list of origins. Fields such as `unit`, `system` and `program` on a number are extra details.
- In contract 3 a group can share measures with another group. Group ids are not measure ids. A difference can refer to an empty cell, and its text need not specify any ids.
- Omit the row day when no one-day view shows a number. A supplied contract 3 day is a date or an object keyed by one-day views. Only views showing numbers require dates. Coverage is optional. Check each supplied pair for nonnegative integers in order, without recounting runtimes.
- An explanation can cover all measures or name individual ones. Check even unused explanations, and fill each gap from its view or the wildcard. Treat `words` like `notes` (a list of nonblank texts). A command may be null in contract 3.
- Diagnostics follow input order, with missing fields after the fields present in the same object.

### Harmless edits to sample 1

The 12 cases in `GOOD_EDITS` add an unknown field at each of six levels (root, model, row, cell, number and measured value), empty the provenance link, omit a model link, omit optional digits, omit best marks, append a same-day record of the same runtime without selecting it, or set a measurement and both endpoints to zero. Each change is tested independently.

