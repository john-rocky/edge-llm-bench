# Which runtime is measured on which device

`scripts/build_summary.py` makes this page from `device-runs.csv`; it overwrites an edit by hand. A cell says on which processors of the
device a runtime was measured and, for each of them, how many models have a stored run that counts
([which runs count](../../methodology/fairness-rules.md)): "GPU 24" = 24 models on the GPU. Several files of one model count once, and a
phone of a device lab is in the same line as our own phone of that name. On a lab phone a run on the CPU counts even where the phone held
the limit of its clock more than 15 % below the maximum; the rules say when such a run of our own phones counts. A build without a
release number, a nightly build for example, counts only where no release ran the same file in the same test. The runs are text tasks:
a short chat, long inputs and the engines' own speed tests. "–": no such run is stored, which does not mean that the runtime cannot run
there. A device without a line has no stored run that counts. "Newest run" is the day of the newest run that counts. The columns
`model_id` and `model_file` of `device-runs.csv` name the models and their files.

| Device | LiteRT-LM | llama.cpp | MLX (Swift package) | MLX (Python package) | ExecuTorch | ONNX Runtime | Core AI | Newest run |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Galaxy S25 Ultra | CPU 5, GPU 5 | – | – | – | – | – | – | 2026-10-28 |
| Galaxy S26 | CPU 23, GPU 26, NPU 1 | CPU 8, GPU 12, NPU 5 | – | – | CPU 3 | CPU 3 | – | 2026-12-23 |
| Pixel 8a | CPU 16, GPU 18 | CPU 11 | – | – | CPU 3 | CPU 2 | – | 2026-12-23 |
| Pixel 9 | CPU 4, GPU 5 | – | – | – | – | – | – | 2026-10-23 |
| Pixel 11 Pro | CPU 16, GPU 17 | CPU 7 | – | – | – | – | – | 2026-12-23 |
| iPhone 16 Pro | CPU 2, GPU 2 | – | – | – | – | – | – | 2026-10-16 |
| iPhone 17 Pro | GPU 27 | GPU 6 | GPU 5 | – | – | – | GPU 3, NPU 3 | 2026-12-10 |
| iPhone 18 Pro | CPU 4, GPU 7 | CPU 7, GPU 11 | GPU 7 | – | CPU 3 | CPU 3 | GPU 3, NPU 4 | 2026-12-24 |
| Mac Studio (M4 Max) | CPU 6, GPU 23, NPU 1 | GPU 13 | GPU 15 | GPU 6 | CPU 3, GPU 3 | CPU 3, GPU 3 | GPU 3, NPU 5 | 2026-12-23 |
| Stealth 16 AI+ B3WI (Core Ultra 9 386H / RTX 5080 Laptop) | CPU 5, GPU 5, integrated GPU 5, NPU 1 | CPU 5, GPU 5 | – | – | – | – | – | 2026-12-23 |

## Other tasks

Runs of these tasks are stored too. The page of a task says how it is measured.

| Task | Runtime | Devices |
| --- | --- | --- |
| [A long chat](../../methodology/endurance.md), `endurance-chat-*` | LiteRT-LM | Galaxy S26: GPU; Pixel 8a: GPU; iPhone 17 Pro: GPU; Mac Studio (M4 Max): GPU |
| [Speech recognition](../../docs/asr-rtf-v1.md), `asr-rtf-*` | LiteRT-LM | Galaxy S26: CPU, GPU; iPhone 18 Pro: CPU, GPU; Mac Studio (M4 Max): CPU, GPU |
| [A question about an image](../../docs/vl-response-v1.md), `vl-*` | LiteRT-LM | Galaxy S26: CPU, GPU; Mac Studio (M4 Max): CPU, GPU |
| [Speech output](../../docs/tts-rtf-v1.md), `tts-rtf-*` | LiteRT | Galaxy S26: CPU; Mac Studio (M4 Max): CPU |
