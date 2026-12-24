# granite-4.2-8b on an M4 Max: CPU with YNNPACK on, CPU with YNNPACK off

- 2026-12-24, Mac Studio (M4 Max), macOS 27.0 (26A428), the released litert-lm 0.21.0 package from PyPI.
- File: litert-community/granite-4.2-8b, granite-4.2-8b_int4_decode-lookup.litertlm, 5156896768 bytes, sha256 48088627bda42d447c67d0df05cc31b3befddf17f64d33ebc315911de00a87b7.
- A launch is one process: a warm-up call and three more calls, each with 1,024 tokens in and 256 out, context 2,048. The number of a launch is that of the call after the warm-up, call 2; for a CPU launch it is that of the first of calls 2 to 4 during which other programs on the machine used, on average, at most 3 performance cores (`others_performance_cores` in `calls.tsv`).
- Order of the launches: Y X X Y. Y = `--backend cpu --enable-ynnpack true --cache memory`, X = `--backend cpu --enable-ynnpack false --cache memory`.
- This is a second run of the same file on the same day, because in the first one (the folder without `r2`) fewer than two launches with the same CPU options count. The launches that count are taken from both folders.
- Command of a launch: `python bench_calls.py benchmark <file> <the options of X or Y> -p 1024 -d 256 --max-num-tokens 2048 --runs 3 --prompt "$(cat prompt.txt)"`. `bench_calls.py` starts the released `litert-lm` and prints the numbers of every call.
- The CPU launches used `--cache memory` (“Caches compiled artifacts in RAM” in the tool's help). With `--cache no`, as in the other Mac folders, a CPU launch of this file passed 24 GB of memory within ten seconds and was not run to the end.
- The test question is `prompts/text/long-context-1024-gen256.txt` of this repository.

| file | what it holds |
|---|---|
| `calls.tsv` | one line a call; `arm` = X or Y, `block` = which time through the order, `others_performance_cores` = the performance cores that other programs on the machine used during that call (mean; “-” for the warm-up call) |
| `results.tsv` | one line a launch, with `arm` and `block` as above; `waited_s` = seconds waited before the launch for the machine to be less busy, `others_call2` = CPU cores that other programs used during call 2 (mean; `others_call2_high` = the highest half second), `others_performance_call2` = the performance cores among them, `others_calls2_4` = CPU cores that other programs used during calls 2 to 4 (mean) |
| `env.txt` | the machine, the version, the file and the order |
| `prompt.txt` | the text that the timed calls read |
| `01_G_b1.log` and so on | the output of a launch; the file name gives the launch number, its options (the letter above) and which time through the order (b1, b2) |
| `answer_G.log` and so on | the reply to one test question |
| `probe_G.log` and so on | a short verbose run: which delegate takes the model’s operations |
| `probes.txt` | how the answer run and the probe run ended, one line for each set of options; OK means that the run came to its end, it says nothing about the reply |
| `END` | the time of the end and the number of launches |
