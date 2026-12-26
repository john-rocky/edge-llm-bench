# ONNX Runtime's `validationMode` on a Mac's GPU

Mac with an M4 Max (Mac16,9), 128 GB, macOS 27.0, 2026-12-26, 09:16 to 09:26 JST. A trial of a setting: its launches compare with each other only. No page and no table of rows reads this folder.

onnxruntime-genai 0.17.1, onnxruntime 1.30.0, onnxruntime-ep-webgpu 0.4.0; `onnx-community/Qwen3-0.6B-ONNX` and `Qwen3-4B-ONNX`, both `webgpu-int4-kld-block-32`. 1,355 prompt tokens, 256 reply tokens. Two launches a form in the order A B C C B A, four passes each, passes 2 to 4 count.

**Whole task, s**

| `validationMode` | Qwen3 0.6B | Qwen3 4B |
|---|---|---|
| `basic`, as the folders are published | 1.777, 1.792 | 4.914, 4.900 |
| `disabled`, which the maker's guide names for benchmarks | 1.772, 1.776 | 4.908, 4.899 |
| left out | 1.785, 1.778 | 4.914, 4.904 |

No form is 1 % faster than another. The rows keep the folders as they are published. `launches.tsv` has every launch.
