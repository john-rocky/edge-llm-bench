# LiteRT-LM console fixtures (android/bench/selftest.py)

Stored logs and synthetic console examples for the LiteRT-LM parser.

| file | what |
|---|---|
| `synthetic-v0.18-two.console.txt` | Two per-call blocks with captured output and a final aggregate |
| `synthetic-v0.18-chat.console.txt` | Column-zero marker |
| `synthetic-v0.21-*.console.txt` | Thought and first step on CPU and GPU |
| `synthetic-v0.18.0-gpu-native-benchmark-1024x256.console.txt` | synthetic: the protocol path's form as `runtime/engine/litert_lm_lib.cc` v0.18.0 prints it (one glog-prefixed `BenchmarkInfo:`, no reply, no aggregate), made-up values; replace with a measured log |
| `s26-main-b7c40ea81-gpu-qwen3-0.6b-long-context-1024-gen256.console.txt` | Galaxy S26, 2026-10-20 08:04 UTC, `litert_lm_advanced_main` built at LiteRT-LM main b7c40ea81 (the side build `main-b7c40ea81`), GPU, litert-community/Qwen3-0.6B `Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm`, the 1K text task at `--max_num_tokens=2048`: two prefill turns per iteration (Turn 1 = the 1,355-token prompt, Turn 2 = 2 tokens after the reply), which the parser reads as Turn 1. Source log sha256 5889fa55…, `results/raw/2026-10-20-dashboard-v1-s26-oct20-gpu-a-android/app-path-android/` |
| `s26-v0.19.0-gpu-qwen3-0.6b-short-chat.console.txt` | Galaxy S26, 2026-10-30 19:58 UTC, `litert_lm_main` v0.19.0 (the release build, `android/bin/v0.19.0`), GPU, litert-community/Qwen3-0.6B `Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm` (03e7da1e…), short-chat: one column-zero `BenchmarkInfo:` with two prefill turns (Turn 1 = the 19-token prompt, Turn 2 = 148 tokens after the reply), read as Turn 1. Source log sha256 4a6e78b0…, `results/raw/2026-10-31-v0190-paths-s26-android/app-path-android/` |
| `s26-v0.19.0-gpu-qwen3-0.6b-long-context-1024-gen256.console.txt` | the same phone and build, 19:58 UTC, `litert_lm_advanced_main`, the 1K text task at `--max_num_tokens=2048`: two iterations of two prefill turns (Turn 1 = the 1,355-token prompt, Turn 2 = 2 tokens), then an `Aggregated BenchmarkInfo` block. Source log sha256 8a782aa1…, same dir |
| `s26-v0.19.0-gpu-qwen3-0.6b-native-benchmark-1024x256.console.txt` | the same, 19:59 UTC, the 1024/256 protocol at `--max_num_tokens=2048`: one prefill turn of 1,024, one decode turn of 256 (the measured log the synthetic v0.18.0 fixture above asks for, on v0.19.0). Source log sha256 d5de6cba…, same dir |
| `linux-x86_64-v0.21.0-package-cpu-qwen3-0.6b-native-benchmark-1024x256.console.txt` | Linux x86-64, 2026-12-22 21:17 UTC, the whole output of `scripts/litertlm_package_bench.py` on the `litert_lm_api` 0.21.0 wheel, CPU, 4 threads, litert-community/Qwen3-0.6B `Qwen3-0.6B.litertlm` (c5f39b41…), `--context 2048 --prefill 1024 --decode 256 --runs 4`: one `LITERTLM_RUN` line per run with the counts and speeds the engine reports, and the delegate of each signature at the VERBOSE level. Other jobs used the host's cores: the speeds are not a measurement. sha256 0eacca55… |
