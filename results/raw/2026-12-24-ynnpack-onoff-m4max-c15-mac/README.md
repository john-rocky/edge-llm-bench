# MiniCPM5-15B-A2.5B-GPU-LiteRT on an M4 Max: GPU, CPU with YNNPACK off

- 2026-12-24, Mac Studio (M4 Max), macOS 27.0 (26A428), the released litert-lm 0.21.0 package from PyPI.
- File: mlboydaisuke/MiniCPM5-15B-A2.5B-GPU-LiteRT, MiniCPM5-15B-A2.5B_gpu.litertlm, 8288837552 bytes, sha256 41086ab5395b9e59e859f8a3ce38764b510e1a779fd601cca5dfd5ae17348c9d. This is the file at commit dc6739c on Hugging Face; the current file has the same weights and is marked GPU only.
- A launch is one process: a warm-up call and three more calls, each with 1,024 tokens in and 256 out, context 2,048. The number of a launch is that of the call after the warm-up, call 2; for a CPU launch it is that of the first of calls 2 to 4 during which other programs on the machine used, on average, at most 3 performance cores (`others_performance_cores` in `calls.tsv`).
- Order of the launches: G X X G. G = `--backend gpu`, X = `--backend cpu --enable-ynnpack false`.
- With Y = `--backend cpu --enable-ynnpack true` the model was asked the test question once, after the timed launches. It crashed before the first word (exit code 138, a bus error, in `probes.txt`; `answer_Y.log` is empty); Y was not timed.
- Command of a launch: `python bench_calls.py benchmark <file> <the options of G or X> -p 1024 -d 256 --max-num-tokens 2048 --runs 3 --cache no --prompt "$(cat prompt.txt)"`. `bench_calls.py` starts the released `litert-lm` and prints the numbers of every call.
- Launches 2 and 3 are not counted: during each of their calls 2 to 4, other programs used more than 3 performance cores on average.
- Launches 5 and 6 were added after the planned ones, because fewer than two launches with the same CPU options counted until then.
- The test question is `prompts/text/long-context-1024-gen256.txt` of this repository.

| file | what it holds |
|---|---|
| `calls.tsv` | one line a call; `arm` = G or X, `block` = which time through the order, `others_performance_cores` = the performance cores that other programs on the machine used during that call (mean; “-” for the warm-up call) |
| `results.tsv` | one line a launch, with `arm` and `block` as above; `waited_s` = seconds waited before the launch for the machine to be less busy, `others_call2` = CPU cores that other programs used during call 2 (mean; `others_call2_high` = the highest half second), `others_performance_call2` = the performance cores among them, `others_calls2_4` = CPU cores that other programs used during calls 2 to 4 (mean) |
| `env.txt` | the machine, the version, the file and the order |
| `prompt.txt` | the text that the timed calls read |
| `01_G_b1.log` and so on | the output of a launch; the file name gives the launch number, its options (the letter above) and which time through the order (b1, b2) |
| `answer_G.log` and so on | the reply to one test question |
| `probe_G.log` and so on | a short verbose run: which delegate takes the model’s operations |
| `probes.txt` | how the answer run and the probe run ended, one line for each set of options; OK means that the run came to its end, it says nothing about the reply |
| `END` | the time of the end and the number of launches |
