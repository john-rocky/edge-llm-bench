# 2026-12-23, evening: 29 short-chat rows on Windows, five passes in every launch

The rows of `matrices/dashboard-windows-v1.cells` without the NPU row, from 17:35 to 19:35 JST, on LiteRT-LM v0.21.0 and
llama.cpp b13368. The runtimes of a model ran in turn; the Intel GPU rows ran last, one after the other.

Two rows of the list were not measured that evening. They keep a number of earlier that day, read the older way, the first pass of a
launch:

- Qwen3 4B on the Intel GPU, 28.0 tokens/s in the reply: two launches at 12:19, `2026-12-23-windows-repeat`. It was the last of the
  evening's list and had not started when the time for the run was over.
- Gemma 4 E2B on the NPU, 51.5 tokens/s: one launch at 09:46, `2026-12-23-windows-igpu`. A second one had a login and is out.

Each launch does the task five times in one process: LiteRT-LM with `--num_iterations=5`, llama.cpp by five equal requests
to one `llama-server`. The number of a launch is the middle one of its passes 2 to 4, the number of a row the middle one of
its launches (`methodology/fairness-rules.md` cold-warm-split). Pass 1 is the cold number. Pass 5 only shows whether a launch
was still getting faster: in Qwen3 4B on llama.cpp's Vulkan and CUDA builds it was, in the prompt.

## Launches that are in no number

- The first launch of every LiteRT-LM, Vulkan and CUDA row: it wrote the engine's or the driver's caches.
- Four launches during which somebody logged into the PC (`conditions.sshConnections`, the flag `login-while-running`). Their
  rows have two launches left, so they have a number and no order.

| start, JST | row | launch |
|---|---|---|
| 17:41:29 | Qwen3 0.6B `llama.cpp` | 3 of 3 |
| 17:56:36 | Gemma 4 E2B `llama.cpp` | 2 of 3 |
| 18:04:36 | Gemma 4 E2B `llama.cpp-gpu` | 2 of 4 |
| 19:34:32 | Gemma 4 E4B `litert-lm-gpu-igpu` | 4 of 4 |

## Other programs beside a launch that counts

One second before and one second after every launch the record holds how busy the PC was. In three rows a counted launch had
one core or more of other programs beside it, most of it `MsMpEng` (Windows' virus scanner), `System` and
another app: Gemma 4 E4B `litert-lm-gpu` and `llama.cpp-gpu`, and Qwen3 1.7B `litert-lm-gpu-igpu`. These rows keep their number.
