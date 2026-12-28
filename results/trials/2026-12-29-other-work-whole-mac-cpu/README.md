# Other work on the CPU of a Mac Studio (M4 Max): what it costs a runtime

Other programs run on a Mac while a model is timed. This page counts how much slower a pass was when they kept more of the Mac busy. The table holds the first lines "whole machine" of [`devices/beside-cost.tsv`](../../../devices/beside-cost.tsv), which is counted again when new runs on a Mac's CPU come in. An order between two runtimes there allows for these losses ([`fairness-rules.md`](../../../methodology/fairness-rules.md)).

**What was read.** The load of the whole Mac during a pass: the busy time of all 16 cores less the runtime's own, in cores. Programs that live only for a moment are in it too. Where a program makes one pass a launch, the load is that of the launch.

**How it was counted.** A pass is compared with its own row: the same file, sampler setting, version, number of threads, context length and task, in the same set of runs. The reference is the middle of the row's passes with less than 2.5 cores of other work, from two such passes on. With just one such pass the row is left out. With none, the reference is the middle of the launch whose highest load was lowest, if that load was under 3.5 cores. That launch is left out of the losses. Only passes marked `cold=0` count, including the single pass of an ExecuTorch launch marked that way. The loss says by how many percent the reference was faster than the pass. The table has the loss that nineteen of twenty passes stayed within, and the largest one where there are fewer than twenty. So a runtime with more passes gets no more room than another one. A line counts from five launches on.

| Runtime | Threads | Number | Prompt | Other cores | Launches | Passes | Loss | Reference |
|---|---:|---|---|---|---:|---:|---:|---|
| ExecuTorch | 8 | prompt | 1K and longer | 2.5 to 4 | 7 | 7 | 1.9% | least load |
| ExecuTorch | 8 | reply | any | 2.5 to 4 | 10 | 10 | 4.1% | least load and quiet |
| LiteRT-LM | 4 | prompt | 1K and longer | 2.5 to 4 | 13 | 32 | 2.5% | least load and quiet |
| LiteRT-LM | 4 | prompt | short chat | 2.5 to 4 | 15 | 35 | 9.8% | least load and quiet |
| LiteRT-LM | 4 | reply | any | 2.5 to 4 | 28 | 67 | 3.0% | least load and quiet |
| LiteRT-LM | 4 | reply | any | 4 to 6 | 7 | 17 | 3.2% | least load and quiet |
| ONNX Runtime GenAI | default | prompt | 1K and longer | 2.5 to 4 | 12 | 18 | 7.4% | quiet |
| ONNX Runtime GenAI | default | prompt | short chat | 2.5 to 4 | 8 | 15 | 4.9% | quiet |
| ONNX Runtime GenAI | default | reply | any | 2.5 to 4 | 20 | 33 | 13.3% | quiet |
| ONNX Runtime GenAI | default | reply | any | 4 to 6 | 7 | 10 | 23.4% | quiet |

**What it does not show**

- This Mac was never empty. Beside the quiet passes too, other programs kept 1.1 to 2.5 cores busy. What that costs was not measured. Every runtime was timed beside it.
- A loss holds what launches differ by anyway, most of all in the short prompt of a short chat.
- The lines hold for this Mac, these runtimes and these numbers of threads.

[`passes.tsv`](passes.tsv) has every pass. `set` is the day of the runs and what ran, `launch` one start of the program (for the set of 26 December, which is in `results/raw`, the name of its record). `python3 scripts/count_beside_cost.py --check` counts `devices/beside-cost.tsv` again from these passes and from the rows of the Mac's CPU in the summary.
