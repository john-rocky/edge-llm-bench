# llama.cpp

The reference C++ implementation of GGUF inference, with a Metal backend on Apple platforms.

- Repository: <https://github.com/ggml-org/llama.cpp>
- License: MIT
- Backend: Metal (or CPU NEON) on iOS

## Strengths

- Broadest model coverage of any local LLM runtime — anything that has been GGUF-converted.
- Mature quantization story (Q4_K_M, Q5_K_M, IQ4_XS, etc.) with well-understood quality/speed tradeoffs.
- Tiny binary footprint after stripping unused features.
- Battle-tested across desktop, mobile, web.

## Weaknesses

- C API. A Swift app needs a wrapper of its own.
- No native streaming primitive — caller manages a token-eval loop.
- Cancellation requires manual flag checking.
- Build-time configuration matters (`LLAMA_METAL`, `GGML_NATIVE`, etc.); a misconfigured build is silently slower.

## How it runs here

- iPhone and Mac: [`LlamaCppRuntime.swift`](../ios/BenchmarkApp/Sources/Runtimes/LlamaCppRuntime.swift) calls the release's own `llama.xcframework`, which `ios/BenchmarkApp/scripts/bootstrap.sh` downloads.
- Android and Windows: the release's own command line programs ([`methodology/android.md`](../methodology/android.md), [`windows/README.md`](../windows/README.md)).

What is measured: [`results/summary/README.md`](../results/summary/README.md#which-runtime-is-measured-on-which-device).
