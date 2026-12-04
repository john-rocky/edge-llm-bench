# python-envs — Python environments used for published benchmarks

The `pip list --format=freeze` snapshots were taken on 2026-08-05.
They make the Python environments for published benchmarks reproducible. The files
record the versions that were installed when the measurements were taken, including
`pip` and, for lt092run, the model conversion packages installed in the same environment.

| spec | venv it snapshots | python | role in published rows |
|---|---|---|---|
| `venv-litert015.requirements.txt` | `.venv-litert015` (repo root, git-ignored) | 3.14.6 | `scripts/gsm8k_litert_pip_thinking.py` — released-0.15.0-dylib cross-validation of the ctx4096 yardstick pair (89/92), per-question agreement |
| `lt0150run.requirements.txt` | `$VENV_ROOT/lt0150run` | 3.14.6 | 0.15 runs for the version comparison on the same tool, plus the paired resident memory measurements (`litert-lm` CLI, `scripts/bench_litert_015_mac_speed.sh`) |
| `lt092run.requirements.txt` | `$VENV_ROOT/lt092run` | 3.10.13 | 0.14 runs for the same comparison (litert-lm 0.14.0). This environment also converts models with litert-torch **0.9.1 release** (required for int4 conversion because development checkouts produced artifacts that failed to delegate on iOS) and ai-edge-litert 2.1.6. Most of the 83 listed packages support conversion. |

To recreate the environments, install the versions in the requirements files. Set VENV_ROOT to the absolute path to the parent directory for the virtual environments listed with that variable.

```bash
python3.14 -m venv .venv-litert015 && .venv-litert015/bin/pip install -r tools/python-envs/venv-litert015.requirements.txt
python3.14 -m venv "$VENV_ROOT/lt0150run" && "$VENV_ROOT/lt0150run/bin/pip" install -r tools/python-envs/lt0150run.requirements.txt
python3.10 -m venv "$VENV_ROOT/lt092run"  && "$VENV_ROOT/lt092run/bin/pip" install -r tools/python-envs/lt092run.requirements.txt
```

Pin registry: `environment.lock.json` → `python_instruments` (update both in the same
commit when a capture changes an environment).
