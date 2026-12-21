#!/usr/bin/env python3
"""No-network regression tests for prefetch_models.py."""
from contextlib import redirect_stdout, redirect_stderr
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import prefetch_models as p

REV = "a" * 40


def main(root):
    cache = root / "hub"
    # Include compiled IDs whose file names cannot be inferred from the suffix,
    # an extra catalog ID with a nested GGUF, and a conflicting compiled ID.
    extra = root / "extra.json"
    extra.write_text(json.dumps({"llama.cpp": [{
        "id": "org/repo-GGUF/file-Q8_0", "hfRepoId": "org/repo-GGUF",
        "hfFilePatterns": ["sub/file-Q8_0.gguf"], "primaryFile": "sub/file-Q8_0.gguf",
    }], "litert-lm": [{
        "id": "litert-community/Qwen3-1.7B/int8", "hfRepoId": "wrong/repo",
        "hfFilePatterns": ["wrong.litertlm"], "primaryFile": "wrong.litertlm",
    }]}))
    cells = root / "fake.cells"
    cells.write_text("""# header
mac litert-lm litert-community/Qwen3-1.7B/int8 short-chat
mac llama.cpp org/repo-GGUF/file-Q8_0 short-chat
mac mlx-swift mlx-community/Qwen3-0.6B-4bit short-chat anchor=1
mac executorch own/qwen short-chat
mac core-ai own/qwen short-chat
mac litert-lm missing/ignored short-chat exclude=broken
mac llama.cpp missing/ignored short-chat manual=1
android litert-lm missing/ignored short-chat
mac mlx-swift mlx-community/Qwen3-0.6B-4bit native-benchmark-1024x256
""")
    with patch.dict(os.environ, {"HOME": str(root), "BENCH_EXTRA_CATALOG": str(extra), "HF_HOME": str(root),
                                 "HF_HUB_CACHE": str(cache)}, clear=True):
        catalog = p.catalogs()
        rows = p.resolve_rows(cells, "mac", catalog)
        assert p.cache_dir() == cache.resolve()
        assert [row.line for row in rows] == ["2", "3", "4", "5", "6", "10"]
        lite, gguf, mlx = [row.target for row in rows[:3]]
        assert (lite.repo, lite.patterns) == ("litert-community/Qwen3-1.7B", ("Qwen3_1.7B.litertlm",))
        assert (gguf.repo, gguf.patterns) == ("org/repo-GGUF", ("sub/file-Q8_0.gguf",))
        assert mlx.repo == "mlx-community/Qwen3-0.6B-4bit"
        assert mlx.patterns == ("*.safetensors", "*.json", "*.model", "*.tiktoken", "*.jinja")
        assert rows[3].target is None and rows[4].target is None and rows[-1].target == mlx
        print("PASS catalog, extra precedence, runtime ID forms, anchors, local exports and skipped lines")

        onnx = root / "onnx.cells"
        folder = "onnxruntime/cpu_and_mobile/cpu-int4-kld-block-128"
        onnx.write_text(f"mac onnxruntime-genai onnx-community/Qwen3-0.6B-ONNX short-chat file={folder} revision={REV}\n")
        target = p.resolve_rows(onnx, "mac", catalog)[0].target
        assert target.revision == REV and target.patterns == (f"{folder}/*",)
        plan = p.live_plan(cache, target, (REV, {f"{folder}/genai_config.json": 4,
                                               f"{folder}/model.onnx": 10, "other/model.onnx": 99}))
        assert sum(plan.missing.values()) == 14
        print("PASS pinned ONNX folder resolution for weekly parts a and b")

        files = {
            lite.repo: {lite.primary: 8, "other.litertlm": 200},
            gguf.repo: {gguf.primary: 16, "sub/file-Q4_K_M.gguf": 300},
            mlx.repo: {"config.json": 2, "model-00001-of-00002.safetensors": 6,
                       "model-00002-of-00002.safetensors": 7, "tokenizer.json": 3,
                       "merges.txt": 1_700_000, "README.md": 999},
        }
        plan = p.live_plan(cache, mlx, (REV, files[mlx.repo]))
        assert set(plan.files) == {"config.json", "model-00001-of-00002.safetensors",
                                   "model-00002-of-00002.safetensors", "tokenizer.json"}
        print("PASS MLX download patterns exclude merges.txt and README.md")
        calls, queries = [], []

        def model_info(repo, revision, files_metadata):
            assert files_metadata and revision == "main"
            queries.append(repo)
            return SimpleNamespace(sha=REV, siblings=[SimpleNamespace(rfilename=n, size=b)
                                                       for n, b in files[repo].items()])

        def put(repo, filename, size):
            base = p.repo_dir(cache, repo)
            ref = base / "refs/main"
            ref.parent.mkdir(parents=True, exist_ok=True)
            ref.write_text(REV)
            snapshot = base / "snapshots" / REV / filename
            snapshot.parent.mkdir(parents=True, exist_ok=True)
            blob = base / "blobs" / filename
            blob.parent.mkdir(parents=True, exist_ok=True)
            blob.write_bytes(b"x" * size)
            if not snapshot.is_symlink():
                snapshot.symlink_to(blob)
            return snapshot

        put(lite.repo, lite.primary, 8)
        put(mlx.repo, "config.json", 2)
        put(mlx.repo, "model-00001-of-00002.safetensors", 6)
        put(mlx.repo, "model-00002-of-00002.safetensors", 1)  # truncated
        broken = put(mlx.repo, "tokenizer.json", 3)
        broken.resolve().unlink()  # a dangling cache symlink

        def download(**kwargs):
            calls.append(kwargs)
            repo = kwargs["repo_id"]
            for filename in kwargs["allow_patterns"]:
                put(repo, filename, files[repo][filename])

        hub = SimpleNamespace(HfApi=lambda: SimpleNamespace(model_info=model_info), snapshot_download=download)
        with patch.dict(sys.modules, {"huggingface_hub": hub}):
            def run(free, *options):
                out, err = StringIO(), StringIO()
                with patch.object(p, "free_space", return_value=free), redirect_stdout(out), redirect_stderr(err):
                    rc = p.main([str(cells), *options])
                return rc, out.getvalue(), err.getvalue()

            # 16 GGUF + 7 truncated shard + 3 missing tokenizer, counted once
            # even though MLX appears on two measured lines.
            need = 26
            rc, out, err = run(p.MIN_FREE + need - 1)
            assert rc == 3 and not calls and "26 unique bytes needed" in out and "50 GB" in err
            assert f"{lite.primary}\tcached\t0" in out and "\tlocal\t0" in out
            print("PASS cache completeness and 50 GB guard (one byte below boundary, no downloads)")
            rc, out, err = run(p.MIN_FREE + need)
            assert rc == 0, (out, err)
            assert len(calls) == 2 and calls[0]["allow_patterns"] == [gguf.primary]
            assert calls[1]["allow_patterns"] == ["model-00002-of-00002.safetensors", "tokenizer.json"]
            assert calls[1]["force_download"] and all(Path(call["cache_dir"]).resolve() == cache.resolve() for call in calls)
            assert len(queries) == 6  # one metadata request per distinct repo per invocation
            calls.clear()
            rc, out, err = run(p.MIN_FREE)
            assert rc == 0 and not calls and "0 unique bytes needed" in out
            print("PASS partial cache repair, exact missing files, duplicate rows, equal boundary and cached rerun")

            rc, out, err = run(p.MIN_FREE, "--dry-run")
            assert rc == 0 and "cached (manifest unverified)\t0" in out and "cached (local files)\t0" in out
            assert str(p.repo_dir(cache.resolve(), mlx.repo) / "snapshots" / REV) in out

            broken.resolve().unlink()
            with patch.object(hub, "snapshot_download", side_effect=RuntimeError("mock download failure")):
                rc, out, err = run(p.MIN_FREE + need)
                assert rc == 4 and "mock download failure" in err
            rc, out, err = run(p.MIN_FREE + need, "--dry-run")
            assert rc == 0 and not calls and "Offline resolution" in out and len(queries) == 12
            assert "missing (broken cache link)" in out
            print("PASS download failure exit 4 and offline dry-run")

            # A staged file must take precedence over the Hub even when the
            # runner's repo folder contains several different catalog files.
            cells.write_text("mac litert-lm litert-community/Qwen3-1.7B/int8 short-chat\n"
                             "mac mlx-swift mlx-community/Qwen3-0.6B-4bit short-chat\n")
            staged_root = root / "staged"
            with patch.dict(os.environ, {"BENCH_MODELS_DIR": str(staged_root)}):
                lite_path = staged_root / "litert-lm" / lite.repo.replace("/", "__") / lite.primary
                lite_path.parent.mkdir(parents=True)
                (lite_path.parent / "other.litertlm").write_bytes(b"wrong model")
                assert p.staged_location(rows[0]) is None
                lite_path.write_bytes(b"staged model")
                mlx_dir = staged_root / "mlx-swift" / mlx.repo.replace("/", "__")
                mlx_dir.mkdir(parents=True)
                (mlx_dir / "config.json").write_text("{}")
                for options in ((), ("--dry-run",)):
                    rc, out, err = run(p.MIN_FREE, *options)
                    assert rc == 0 and out.count("\tstaged\t0\t") == 2, (out, err)
                    assert str(lite_path) in out and str(mlx_dir) in out
                    assert not calls and len(queries) == 12
            print("PASS staged LiteRT-LM and MLX files bypass the Hub in both modes")

            # The default Documents layout can be a symlink to another volume.
            docs = root / "Documents/models"
            docs.parent.mkdir()
            docs.symlink_to(staged_root, target_is_directory=True)
            rc, out, err = run(p.MIN_FREE, "--dry-run")
            assert rc == 0 and out.count("\tstaged\t0\t") == 2
            print("PASS default Documents staged model root")
        cells.write_text("mac litert-lm unknown/model short-chat\n")
        with redirect_stderr(StringIO()):
            assert p.main([str(cells)]) == 2
        print("PASS configuration exit 2")

    with patch.dict(os.environ, {"HF_HOME": str(root)}, clear=True):
        assert p.cache_dir() == (root / "hub").resolve()
    with patch.dict(os.environ, {"XDG_CACHE_HOME": str(root)}, clear=True):
        assert p.cache_dir() == (root / "huggingface/hub").resolve()
    with patch.dict(os.environ, {"HOME": str(root)}, clear=True):
        assert p.cache_dir() == (root / ".cache/huggingface/hub").resolve()
    print("PASS HF_HUB_CACHE / HF_HOME / XDG_CACHE_HOME precedence")

    # The Swift cache can be outside the Python cache. Use a fresh HOME so the
    # staged and cached fixtures above cannot hide a lookup bug.
    home = root / "alternate-home"
    alternate = home / "Library/Caches/huggingface/hub"
    mlx_repo = "mlx-community/Qwen3-0.6B-4bit"
    base = p.repo_dir(alternate, mlx_repo)
    snapshot = base / "snapshots" / REV
    snapshot.mkdir(parents=True)
    (base / "refs").mkdir()
    (base / "refs/main").write_text(REV)
    mlx_files = {"config.json": 2, "model.safetensors": 6, "tokenizer.json": 3}
    for name, size in mlx_files.items():
        (snapshot / name).write_bytes(b"x" * size)
    cells.write_text(f"mac mlx-swift {mlx_repo} short-chat\n")
    with patch.dict(os.environ, {"HOME": str(home), "APP_SANDBOX_CONTAINER_ID": "fixture"}, clear=True):
        out = StringIO()
        with redirect_stdout(out):
            assert p.main([str(cells), "--dry-run"]) == 0
        assert "cached (manifest unverified)\t0" in out.getvalue() and str(snapshot.resolve()) in out.getvalue()
        row = p.resolve_rows(cells, "mac", p.catalogs())[0]
        api = SimpleNamespace(model_info=lambda *args, **kwargs: SimpleNamespace(
            sha=REV, siblings=[SimpleNamespace(rfilename=n, size=b) for n, b in mlx_files.items()]))
        download = Mock(side_effect=AssertionError("cached model must not be downloaded"))
        with patch.object(p, "free_space", return_value=p.MIN_FREE), redirect_stdout(StringIO()) as out:
            assert p.prefetch([row], p.cache_dir(), api, download, [None]) == 0
        download.assert_not_called()
        assert "cached\t0" in out.getvalue() and str(snapshot.resolve()) in out.getvalue()
    print("PASS Apple Hub cache location checked in dry and live modes")

    # Direct VL cells have a different local-file lookup and require the
    # runner's checksum stamp when the file is outside the Hub cache.
    vl_repo, vl_file = "litert-community/LFM3-VL-2B-LiteRT", "LFM3-VL-2B_int4_gpu_composite_v0210.litertlm"
    cells.write_text(f"mac litert-lm {vl_repo} vl-describe-catcouch-gen64 file={vl_file}\n")
    vl_dir = home / "vl-models"
    vl_dir.mkdir()
    vl_path = vl_dir / vl_file
    vl_path.write_bytes(b"VL payload")
    with patch.dict(os.environ, {"HOME": str(home), "VL_MODEL_DIR": str(vl_dir)}, clear=True):
        row = p.resolve_rows(cells, "mac", p.catalogs())[0]
        assert p.staged_location(row) is None
        (vl_dir / "HF_SHA256SUMS").write_text(f"{hashlib.sha256(vl_path.read_bytes()).hexdigest()}  {vl_repo}  {vl_file}\n")
        assert p.staged_location(row) == vl_path
        with redirect_stdout(StringIO()) as out:
            assert p.main([str(cells), "--dry-run"]) == 0
        assert "staged\t0" in out.getvalue() and str(vl_path) in out.getvalue()
    print("PASS VL CLI flat staged file and checksum lookup")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="prefetch-selftest-") as temp:
        main(Path(temp))
    print("prefetch models selftest passed")
