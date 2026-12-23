# Trials of settings

Nothing in this folder is ever a row of a page or of a table. `scripts/build_summary.py` reads `results/raw`, and the pages read what it writes; neither reads this folder.

Each folder holds one comparison: the same model and text with two or more settings, files or builds, launched in turn on one device. It is the proof
behind what this repository says about the fastest public form of a runtime: which file, build or setting, on which device. A README gives the
files with their checksums, the order of the launches and the numbers; the logs hold every command and what the program printed.
