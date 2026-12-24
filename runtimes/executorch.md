# ExecuTorch

PyTorch's mobile inference stack, with a CoreML delegate that targets the ANE/GPU.

- Repository: <https://github.com/pytorch/executorch>
- License: BSD
- Backend here: XNNPACK on the CPU, on the Mac also the MLX delegate on the GPU

## Strengths

- PyTorch-native model authoring path — useful for teams that already have PyTorch models.
- CoreML delegate gives ANE/GPU access without writing CoreML manually.
- Active investment from Meta + community.

## Weaknesses

- Newer than llama.cpp / MLX / CoreML-LLM, fewer reference iOS apps.
- Model export pipeline is involved (`torch.export` → ExecuTorch program → CoreML delegation).
- iOS XCFramework distribution exists but build-from-source is non-trivial.

## How it runs here

ExecuTorch's own runners on our own exports: [`docs/executorch-arm-v1.md`](../docs/executorch-arm-v1.md). What is measured: [`results/summary/README.md`](../results/summary/README.md#which-runtime-is-measured-on-which-device).
