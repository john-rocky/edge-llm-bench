| # | Verdict | Decided by | Asked by | Also decided by | Case |
|---|---|---|---|---|---|
| 1 | One runtime is faster than another | `render_leaderboard.py:order` | the week's page, compare on Mac and phones, profile | `compare_starts.py:no_order` (compare on Linux and Windows PCs), `lab_pairs.py:verdict` (two files on a lab's phones) | – |
| 2 | The best number of a row, and the ones behind it | `render_leaderboard.py:ranks` | the week's page | – | – |
| 3 | How many places a runtime wins | `history_page/digest.py:place` | the week's page, digest | – | – |
| 4 | A number changed from one version to the next | `changed.py:verdict` | the week's page, digest, the release notes | `regression_rule.py:apply_verdicts` (a series over many days: page and nightly watch), `regression_watch.py:judge` (a repeated measurement), `sitting_facts.py:moved` (compare, the check of a night), `render_leaderboard.py:agreement` (check-against) | changed |
| 5 | A run took more or less memory | `regression_rule.py:apply_verdicts` | the week's page, nightly watch | `check_against.py:pick_memory` | memory |
| 6 | Two numbers ran the same model file | `history_page/news.py:why_unlike` | the week's page, digest | `check_against.py:_file_status`, `regression_watch.py:same_file`, `regression_watch.py:file_change`, `render_dashboard.py:same_file`, `count_moves.py:alike`, `compare_extra.py:names_listed_file` | file |
| 7 | Two numbers get no order, and why | `render_leaderboard.py:not_ranked` | the tables, the week's page, compare | `history_page/words.py:shorter` (the short words), `history_page/standings.py:higher_unranked`, `no_winner.py:beforehand` (before a run) | – |
| 8 | A cell has no number, and why | `render_dashboard.py:exclusion` | the dashboard, nightly watch | `history_page/standings.py:why_empty`, `history_page/page.py:why_missing`, `history_page/news.py:missing`, `check_against.py:said_why`, `compare.py:refused_cells`, `regression_watch.py:headline_status`, `night_report.py:empty_cells` | empty |
| 9 | A model is not measured this week, and why | `model_list.py:week` | the lists of the week | – | – |
| 10 | A faster form of a file or an engine exists | `render_leaderboard.py:_asked` | the tables, the week's page, compare | – | – |
| 11 | The share of the memory bandwidth that a number uses | `bench_common.py:bandwidth_utilization` | the check of records that cannot be true | `render_dashboard.py:bw_of` and `render_leaderboard.py:generate` (each looks the file's size up in its own way) | bandwidth |
| 12 | A reply goes round in circles | `stored_reply.py:repeats` | the tables, the week's page, compare, check-against | `cell_gate.py:degenerate` (the check after a capture, the four short questions) | loop |
| 13 | A model file answers well enough to be measured | `answer_check.py:usable` | the model list | `compare_starts.py:wrong_answer` (compare on Linux and Windows PCs) | answers |
| 14 | A run failed | `run_flags.py:TABLE` | the tables, check-against, nightly watch | `history_page/news.py:CRASHED`, `history_page/records.py:_stopped` | – |
| 15 | A number is an old one | `render_dashboard.py:build` | the dashboard | `history_page/page.py:stale` | old |
| 16 | The runs behind a number lie far apart | `regression_rule.py:SPREAD_FLAG` | the tables, compare, the check after a capture | `history_page/page.py:runs_apart`, `render_leaderboard.py:REPEATS_APART_PCT` (check-against) | apart |
| 17 | A phone lowered its clock during a run | `render_leaderboard.py:arm_row` | every surface | – | – |
| 18 | Other programs ran beside a number | `render_leaderboard.py:beside_mark` | the tables, the week's page, compare | `run_linux_cpu.py:OTHERS_PERCENT` (compare on Linux and Windows PCs), `cloud_week/quiet_mac.py:RULES` (a rented Mac) | busy |
| 19 | How a number was timed: first run or later, context, older way | `render_leaderboard.py:headline_state` | every surface | – | – |
| 20 | An engine was still getting faster from run to run | `render_leaderboard.py:rising_reason` | the tables, the week's page, compare | – | – |
| 21 | What the exit code of a command means | `exit_codes.py:MEANS` | compare, check-against, digest, page, versions, memory | `regression_watch.py:main`, `version_trigger.py:main`, `pin_watch.py:main` (steps of the nightly job, with the same numbers and two of their own) | exit |
| 22 | Which runs count, and how many models are measured | `render_leaderboard.py:why_not_counted` | the week's page, the tables, check-against, `results/summary/README.md` | `coverage_table.py:section`, `history_page/standings.py:build_lines` | counted |
| 23 | The bits of a model file | `render_leaderboard.py:bits_words` | the tables | `history_page/names.py:bits_of`, `check_against.py:_bits_status` | bits |
| 24 | Which version is newer | `history_page/names.py:version_key` | the week's page, digest | `render_leaderboard.py:_release_numbers`, `mac_program.py:version_key`, `check_against.py:_release`, `version_pins.py:release_of`, `pin_watch.py:version_key`, `version_trigger.py:version_key`, `engine_bisect_lib/builds.py:version_key` | – |
| 25 | A stored number cannot be true | `record_truth.py:doubts` | compare, the check of a night | – | – |
| 26 | What of a phone's week is done, to come or stopped | `night_report.py:build` | the morning report | – | – |
| 27 | Which change of an engine made it slower | `engine_bisect_lib/judge.py:place` | the search for the commit | – | – |
| 28 | Which run, of which version, stands for a runtime in a cell | `history_page/standings.py:mark_newest` | the week's page, digest | `render_dashboard.py:build` (the pinned version, a newer one in a row of its own), `render_leaderboard.py:generate` | run |
| 29 | On which processor a number ran | `render_leaderboard.py:place` | the tables, the week's page, compare | `changed.py:processor` (the limits of a change) | processor |
| 30 | An engine is a build of one's own and no release | `history_page/names.py:own_build` | the week's page, digest | `cloud_week/release.py:own_build`, `mac_program.py:released` | – |
| 31 | Two model ids are one model | `history_page/names.py:model_name` | the week's page, digest | `bench_common.py:logical_model` (the charts, compare, the leaderboard's lists) | model |
