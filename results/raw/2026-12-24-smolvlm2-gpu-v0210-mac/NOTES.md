# SmolVLM2-500M on the Mac's GPU: an answer with LiteRT-LM v0.21.0

2026-12-24, Mac Studio (Mac16,9, Apple M4 Max, 128 GB), macOS 27.0 (26A428). One run on the GPU and one on the CPU,
to see whether an answer comes. No speed was measured.

| backend | exit code | GPU buffers refused in the log | reply |
|---|---|---|---|
| GPU | 0 | 0 | "A tabby cat is lying on a dark fabric, with a white object in the background." |
| CPU | 0 | — | "A tabby cat is lying on a dark fabric, with its eyes wide open." |

On 2026-09-24 the same file gave only end-of-text tokens on this GPU, in three runs. Each of their logs has 128 lines
with "not aligned to 4096" (`results/raw/2026-09-24-vl-response-v1-m4max-mac/logs/`).

- **The same as on 2026-09-24:** the Mac, the macOS build, the model file, the picture and the question.
- **Different:** the engine and the program that calls it. In September that was `litert_lm_advanced_main`, built from
  `main@1dadd00c`. Here it is the command line of the `litert-lm` 0.21.0 package from PyPI.

Model file: `SmolVLM2-500M.litertlm` of `litert-community/SmolVLM2-500M` at revision
`53203d98aaa42cfe7dc088a5ca7e28b02d5bee93`, 360,822,960 bytes, sha256
`b808b328d845a600a33c5295f93d9217487317bd334dbc91b2a8d50e26e60ad0`.

```bash
litert-lm run SmolVLM2-500M.litertlm --backend gpu --vision-backend gpu --cache disk --top-k 1 --verbose \
  --attachment evaldata/vl/cc0-cat-couch-1024/cat_couch_1024.jpg --prompt "Describe this image in one sentence."
```

`gpu.stderr.log` shows the vision encoder and the language model on the GPU as a whole (WebGPU on Metal).
