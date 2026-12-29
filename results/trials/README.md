# Trials of settings

Nothing in this folder is ever a row of a page or of a table. `scripts/build_summary.py` reads `results/raw`, and the pages read what it writes; neither reads this folder. The count of what other work costs on the Mac reads the passes linked below.

Each folder holds one comparison: the same model and text with two or more settings, files or builds, launched in turn on one device. It is the proof
behind what this repository says about the fastest setting of each runtime: which file, build or option, on which device. A README gives the
files with their checksums, the order of the launches and the numbers; the logs hold every command and what the program printed.

- ExecuTorch's MLX exports for Qwen3 on an M4 Max, 24 and 25 December 2026. [Trial](2026-12-25-executorch-forms-m4max-gpu/)
- ExecuTorch's Python package and source build on an M4 Max, 25 December 2026. [Trial](2026-12-25-executorch-package-m4max/)
- MLX's Swift package 3.31.4 beside 3.33.0 on an M4 Max, 27 December 2026. [Trial](2026-12-27-mlx-swift-lm-3.31.4-m4max-gpu/)
- MLX's Swift package 3.31.4 beside 3.33.0 on an iPhone 18 Pro, 28 December 2026. [Trial](2026-12-28-mlx-swift-lm-3.31.4-iphone18pro-gpu/)
- ONNX Runtime GenAI 0.20.0 beside 0.17.1 on an M4 Max, 27 December 2026. [Trial](2026-12-27-onnxruntime-genai-0.20.0-m4max/)
- Other work on the CPU of an M4 Max, read over the whole machine, 29 December 2026. [Trial](2026-12-29-other-work-whole-mac-cpu/)
- llama.cpp b13642 with and without on-chip attention on the Galaxy S26's GPU, 27 and 29 December 2026. [Trial](2026-12-29-llama.cpp-fa-gmem-s26-gpu/)
