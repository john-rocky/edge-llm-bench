# Patches applied to the vendored LiteRT-LM Swift package

`ios/BenchmarkApp/Vendored/` is outside Git's tracking, so replacing the local package copy
discards any patches applied there. Git tracks the patch files in this directory. Reapply
them each time you replace the local package copy.

```bash
cd ios/BenchmarkApp/Vendored/LiteRT-LM
patch -p1 < ../../Vendored-patches/0001-benchmark-maxNumTokens.patch
```

Baseline: LiteRT-LM **v0.16.0** (regenerated 2026-08-17 from the v0.16.0 re-vendor; the
original patch was against v0.13.0 and no longer applied — the upstream signature gained
visionBackend/audioBackend/prompt parameters). Each patch is a diff against the same tag's
`swift/` sources on GitHub, so `patch` applying cleanly is itself the check that the vendored
tree is that version and otherwise unmodified.

## 0001 — `benchmark(maxNumTokens:)`

`LiteRTLM.benchmark()` is the entry point the Gemma-4 protocol specifies for prefill
(`methodology/protocol-gemma4.md`). The protocol pins two things the stock signature
cannot express together:

- prefill exactly 1024, decode 256 — `benchmark()` takes these;
- context length forced to **2048** — `benchmark()` does not take it, and hardcodes
  `maxNumTokens: max(prefillTokens, decodeTokens) + 32`, i.e. **1056** at 1024x256.

The engine reserves the key-value (KV) cache at `maxNumTokens`, which accounts for most of the
measured memory use. The smaller cache explains why the measurements were well below the model card's 1,450 MB.
`Engine.initializeForBenchmark` is module-internal, so the override cannot be written from
outside the package — hence a patch rather than a wrapper in our own sources. (Since 2026-12-23
`../patches/litert-lm-swift-engine-benchmark-public.patch` makes that one method public, for several
forced passes on one engine. A public way in the package would make it needless: `initializeForBenchmark`
public, or a benchmark object that keeps its engine, as `litert_lm.Benchmark` does in Python.)

The patch adds an optional `maxNumTokens:` parameter and defaults it to the stock expression,
so unpatched call sites keep upstream behaviour exactly.

The stock Swift `benchmark()` helper cannot reproduce the
configuration of the Gemma-4 protocol.

### If you re-vendor and forget

`MediaPipeRuntime.nativeBenchmark` passes `maxNumTokens:` explicitly and never relies on the
default, so a stock package **fails to compile** instead of silently reverting the context to
1056. That is deliberate: a build error is a signal, an off-protocol number is not.
