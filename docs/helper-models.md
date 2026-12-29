# Does a helper model change how fast my Mac writes a reply?

A small model guesses the next few tokens (pieces of words). The main model checks them together. If it accepts several, one step can add several tokens to the reply. If it rejects guesses often, making and checking them can take longer than writing the reply alone. This is called speculative decoding, and the small model goes by many names: draft model, drafter, MTP head, DSpark, DFlash.

On an Apple silicon Mac with macOS 27 or newer, follow the [setup instructions](setup.md). From the folder you cloned, list the models, check the time and space needed, then run one.

```sh
./bench helpers
./bench helpers gemma-4-e2b-it --dry-run
./bench helpers gemma-4-e2b-it
```

The list shows the files and their sizes before any downloads. Shared files count once in each total. Each program runs its fastest file in the [model list](model-list.md) if that file has a helper, otherwise the lightest file that has one. A file that others published comes before one converted for this benchmark. Add `--fetch` to download without measuring. You can name several models, limit the run to one program with `--program litert-lm` (give the option again for a second one), or add `--plain` to include programs that only run that model without a helper.

Plug in the Mac, turn off Low Power Mode and close busy programs. The run starts now. Repeat the command after an interruption. It keeps finished models and starts the interrupted model again so its two replies belong to one sitting. It prints the path to a local page under `~/.cache/edge-llm-bench/compare/`. Use `--out FOLDER` to choose another folder.

## Read one question at a time

The [six prompts](../prompts/) ask for a short explanation in English, examples of on-device AI, answers from museum notes, Python code for library loans, arithmetic and an explanation in Japanese. A model that can think before it answers is told not to, where its chat template has a switch for that. Each program runs the same model file twice, once each way. The order changes between questions.

Read the reply speeds in tokens per second, first without the helper and then with it. The ratio divides the second speed by the first. Above one the reply took less time per token with the helper, below one it took more. The percentage counts guesses the model accepted. “None used” means the helper made no guesses. A dash means the value is unavailable. The first token times are in milliseconds. The page also shows the peak memory of both runs in MB, first without the helper. Check “same text” before comparing speeds. Even when both runs choose the most likely token, the replies can differ.

## Where the helper comes from

LiteRT-LM reads a helper inside the model file. In adaptive mode the program decides when to use it. Both halves of a llama.cpp pair use the pinned `llama-server`, which the run fetches. A GGUF can hold its own helper or use a second GGUF. MLX Swift and `mlx-vlm` read a separate helper from another model repository. The [register](../models/drafters.json) gives the files for MTP, DSpark and DFlash. `mlx-vlm` also supports DFlash 2. If an MLX file has several helpers, the benchmark uses the one marked `first` in the register.

`./bench setup mac` installs the Mac program. For `mlx-vlm` you also need a separate Python environment. If it is missing, the command prints the install commands and runs the other programs.
