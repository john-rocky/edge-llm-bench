#!/usr/bin/env python3
"""No-network regression tests for prefetch_models.py."""
from contextlib import redirect_stdout, redirect_stderr
import hashlib
import importlib.util
from io import StringIO
import json
import os
import shutil
from pathlib import Path
import sys
import time
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ["BENCH_MEASURED_FILES"] = os.devnull + "/none"   # made-up files under real names: no record is theirs
import prefetch_models as p  # noqa: E402

REV = "a" * 40


def entry_catalog_test(root):
    """Payload and separate anchor phase resolve through their own catalog in one dry run."""
    swift = root / "ios/BenchmarkApp/Sources/Models/ModelCatalog.swift"
    swift.parent.mkdir(parents=True)
    swift.write_text("")
    models = root / "models"
    models.mkdir()
    catalogs = {}
    for name in ("anchor", "payload"):
        filename = name + ".litertlm"
        path = models / (name + ".json")
        path.write_text(json.dumps({"litert-lm": [dict(id=name, hfRepoId=f"org/{name}", primaryFile=filename,
                                                       hfFilePatterns=[filename])]}))
        catalogs[name] = str(path)
        (root / (name + ".cells")).write_text(f"mac litert-lm {name} short-chat backend=cpu anchor=1\n")
    for name, field in (("tracked-models", "models"), ("artifact-bytes", "artifacts"), ("ortgenai-recipes", "recipes")):
        (models / (name + ".json")).write_text(json.dumps({field: []}))
    out, err = StringIO(), StringIO()
    with patch.object(p, "ROOT", root), patch.dict(os.environ, {"HOME": str(root),
                      "BENCH_EXTRA_CATALOG": catalogs["anchor"], "HF_HUB_CACHE": str(root / "hub")}, clear=True), \
            redirect_stdout(out), redirect_stderr(err):
        rc = p.main([str(root / "payload.cells"), "--anchors", str(root / "anchor.cells"),
                     "--extra-catalog", catalogs["payload"], "--dry-run"])
    assert rc == 0 and "org/anchor" in out.getvalue() and "org/payload" in out.getvalue(), (out.getvalue(), err.getvalue())
    print("PASS dry-run prefetch resolves payload and anchor using their own catalogs")


def runtime_cache_test(root):
    root.mkdir()
    cache, temp = root / "hub", root / "tmp"
    cache.mkdir()
    temp.mkdir()
    cells = root / "gpu.cells"
    large = "litert-community/Qwen3.8-27B/wi4b32_32k"
    small = "litert-community/Qwen3-1.7B/int8"
    line = f"mac litert-lm {large} short-chat"
    cells.write_text(line + "\n")
    with patch.dict(os.environ, {"HOME": str(root), "HF_HUB_CACHE": str(cache), "TMPDIR": str(temp)}, clear=True):
        catalog = p.catalogs()
        target = p.resolve_rows(cells, "mac", catalog)[0].target
        size = 15_380_000_000
        small_entry = catalog["litert-lm", small]
        files = {target.repo: {target.primary: size},
                 small_entry["hfRepoId"]: {small_entry["primaryFile"]: 2_000_000_000}}

        def model_info(repo, **kwargs):
            return SimpleNamespace(sha=REV, siblings=[SimpleNamespace(rfilename=name, size=amount)
                                                       for name, amount in files[repo].items()])

        def download(**kwargs):
            base = p.repo_dir(cache, kwargs["repo_id"])
            ref = base / "refs/main"
            ref.parent.mkdir(parents=True, exist_ok=True)
            ref.write_text(REV)
            for name in kwargs["allow_patterns"]:
                path = base / "snapshots" / REV / name
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("wb") as f:
                    f.truncate(files[kwargs["repo_id"]][name])  # sparse fixture, no actual model bytes

        fetch = Mock(side_effect=download)
        hub = SimpleNamespace(HfApi=lambda: SimpleNamespace(model_info=model_info), snapshot_download=fetch)

        def run(free, *args):
            out, err = StringIO(), StringIO()
            with patch.object(p, "free_space", side_effect=free if callable(free) else None,
                              return_value=free), redirect_stdout(out), redirect_stderr(err):
                rc = p.main([str(cells), *args])
            return rc, out.getvalue(), err.getvalue()

        peak = 19_994_000_000
        with patch.dict(sys.modules, {"huggingface_hub": hub}):
            rc, out, err = run(p.MIN_FREE + size + peak - 1)
            assert rc == 3 and not fetch.called and str(peak) in out and "50 GB" in err
            assert str(temp) in out and str(cache) in out
            rc, out, err = run(p.MIN_FREE + size + peak)
            assert rc == 0 and fetch.call_count == 1, (out, err)
            fetch.reset_mock()
            rc, out, err = run(p.MIN_FREE + peak - 1)
            assert rc == 3 and not fetch.called and "0 unique bytes needed" in out
            assert run(p.MIN_FREE + peak)[0] == 0
            print("PASS 27B default GPU, missing and cached input, combined volume and exact boundary")

            # A Hub snapshot symlink uses the snapshot filename but the
            # target file's mtime and size in the runtime cache key.
            snapshot = p.repo_dir(cache, target.repo) / "snapshots" / REV
            bundle = snapshot / target.primary
            blob = snapshot / "blob"
            bundle.rename(blob)
            bundle.symlink_to(blob)
            os.utime(blob, ns=(1_700_000_000_123_456_789, 1_700_000_000_123_456_789))
            prefix = f"{bundle.name}_1700000000_{size}"
            program = temp / f"{prefix}_mldrift_program_cache.bin"
            weight = temp / f"{prefix}_mldrift_weight_cache.bin"
            # Stale cache keys and a cache in a different directory do not count.
            (temp / f"{bundle.name}_1699999999_{size}_mldrift_program_cache.bin").touch()
            (temp / f"{bundle.name}_1700000000_{size - 1}_mldrift_weight_cache.bin").touch()
            (cache / program.name).touch()
            assert run(p.MIN_FREE + peak - 1)[0] == 3
            program.touch()
            assert run(p.MIN_FREE + size - 1)[0] == 3
            rc, out, err = run(p.MIN_FREE + size)
            assert rc == 0 and f"{size} estimated peak" in out and not fetch.called
            with patch.object(p, "offline_sizes", return_value=({(target.repo, target.primary): size}, {})):
                rc, out, err = run(0, "--dry-run")
            assert rc == 0 and f"{size} estimated peak" in out
            weight.touch()
            assert run(p.MIN_FREE)[0] == 0
            program.unlink()
            assert run(p.MIN_FREE + 4_614_000_000)[0] == 0
            assert run(p.MIN_FREE + 4_614_000_000 - 1)[0] == 3
            print("PASS exact program and weight cache reuse, snapshot symlink and stale keys")

            # The same file in two cells shares its retained programs; the next
            # model adds programs, but weight caches are transient per launch.
            cells.write_text(line + " backend=gpu\n" +
                             f"mac litert-lm {large} native-benchmark-1024x256\n" +
                             f"mac litert-lm {small} short-chat\n")
            # The already-cached large weight contributes zero, so the small
            # model is now the largest missing transient weight cache.
            total = 4_614_000_000 + 600_000_000 + 2_000_000_000
            rc, out, err = run(p.MIN_FREE + 2_000_000_000 + total - 1)
            assert rc == 3 and f"{total} estimated peak" in out and not fetch.called
            weight.unlink()
            total = peak + 600_000_000
            rc, out, err = run(p.MIN_FREE + 2_000_000_000 + total - 1)
            assert rc == 3 and not fetch.called and f"{total} estimated peak" in out, (out, err)
            assert run(p.MIN_FREE + 2_000_000_000 + total)[0] == 0
            fetch.reset_mock()
            print("PASS repeated model, distinct program caches and maximum transient weight cache")

            cells.write_text(line + " backend=cpu\n")
            rc, out, err = run(p.MIN_FREE)
            assert rc == 0 and "0 estimated peak runtime cache bytes" in out and not fetch.called
            assert run(p.MIN_FREE - 1)[0] == 3
            print("PASS CPU-only line has no GPU cache allowance")

            cells.write_text(line + "\n")
            with patch.object(p, "volume_device", side_effect=lambda path: 1 if Path(path).resolve() == Path(cache).resolve() else 2):
                rc, out, err = run(lambda path: p.MIN_FREE if Path(path).resolve() == Path(cache).resolve() else p.MIN_FREE + peak - 1)
                assert rc == 3 and not fetch.called and out.count("Volume ") == 2
                assert run(lambda path: p.MIN_FREE if Path(path).resolve() == Path(cache).resolve() else p.MIN_FREE + peak)[0] == 0
                assert run(lambda path: p.MIN_FREE - 1 if Path(path).resolve() == Path(cache).resolve() else p.MIN_FREE + peak)[0] == 3
            print("PASS separate Hub and TMPDIR volumes checked independently")

        # All-staged sitting must still check the runtime volume, without
        # importing or contacting the Hub. The release override beats TMPDIR.
        staged = root / "Documents/models/litert-lm" / target.repo.replace("/", "__") / target.primary
        staged.parent.mkdir(parents=True)
        staged.write_bytes(b"local bundle")
        override = root / "external-cache"
        with patch.dict(os.environ, {"BENCH_LITERT_CACHE_DIR": str(override)}), \
                patch.dict(sys.modules, {"huggingface_hub": None}):
            peak = 16  # 12-byte bundle + 4 bytes of programs, rounded up
            rc, out, err = run(p.MIN_FREE + peak - 1)
            assert rc == 3 and str(override) in out and str(peak) in out
            assert run(p.MIN_FREE + peak)[0] == 0
            rc, out, err = run(0, "--dry-run")
            assert rc == 0 and str(peak) in out and str(override) in out
            override.mkdir()
            os.utime(staged, (1_700_000_000, 1_700_000_000))
            (override / f"{staged.name}_1700000000_12_mldrift_program_cache.bin").touch()
            assert run(p.MIN_FREE + 12)[0] == 0
            assert run(p.MIN_FREE + 11)[0] == 3
        print("PASS all-staged GPU, cache directory override and offline estimate")

        # Ten distinct small, already-staged models must need only 3.2 GB
        # beyond the reserve (10 x 240 MB programs + one 800 MB weight).
        extra = root / "small-catalog.json"
        entries, lines = [], []
        for index in range(10):
            repo = f"test/small-{index}"
            filename = f"small-{index}.litertlm"
            entries.append(dict(id=repo, hfRepoId=repo, primaryFile=filename,
                                hfFilePatterns=[filename]))
            path = root / "Documents/models/litert-lm" / repo.replace("/", "__") / filename
            path.parent.mkdir(parents=True)
            with path.open("wb") as f:
                f.truncate(800_000_000)
            lines.append(f"mac litert-lm {repo} short-chat")
        extra.write_text(json.dumps({"litert-lm": entries}))
        cells.write_text("\n".join(lines) + "\n")
        with patch.dict(os.environ, {"BENCH_EXTRA_CATALOG": str(extra)}), \
                patch.dict(sys.modules, {"huggingface_hub": None}):
            rc, out, err = run(p.MIN_FREE + 3_200_000_000)
            assert rc == 0 and "3200000000 estimated peak" in out
            assert run(p.MIN_FREE + 3_200_000_000 - 1)[0] == 3
        print("PASS ten distinct small GPU models need only 3.2 GB extra")

        # For a catalog entry without primaryFile, a unique preferred bundle
        # in the snapshot has a knowable cache key. An incomplete file or an
        # ambiguous choice must retain the allowance.
        row = p.Row("1", "litert-lm", "test/fallback", p.Target("test/fallback", ("*.litertlm",)))
        snapshot = root / "fallback-snapshot"
        snapshot.mkdir()
        bundle = snapshot / "fallback.litertlm"
        bundle.write_bytes(b"1234567890")
        os.utime(bundle, (1_700_000_000, 1_700_000_000))
        (temp / "fallback.litertlm_1700000000_10_mldrift_program_cache.bin").touch()
        assert p.runtime_cache(row, files={bundle.name: 10}, snapshot=snapshot).bytes == 10
        assert p.runtime_cache(row, files={bundle.name: 20}, snapshot=snapshot).bytes == 26
        assert p.runtime_cache(row, files={bundle.name: 10, "other.litertlm": 10},
                               snapshot=snapshot).bytes == 13
        print("PASS fallback bundle cache reuse only for a complete, unambiguous choice")


def android_test(root):
    """An Android file's rows name their Hub files, and a file without a row of the platform is no success."""
    cells = root / "android.cells"
    cells.write_text("android llama.cpp org/gguf short-chat runs=3 file=a/x.gguf\n"
                     "android litert-lm org/lm short-chat backend=gpu file=x.litertlm revision=" + "a" * 40 + "\n"
                     "android litert-lm org/lm short-chat exclude=reason\n")
    rows = p.resolve_rows(cells, "android", {})
    assert [(r.target.repo, r.target.patterns, r.target.revision) for r in rows] == [
        ("org/gguf", ("a/x.gguf",), "main"), ("org/lm", ("x.litertlm",), "a" * 40)]
    assert [p.runtime_cache(r) for r in rows] == [None, None]
    empty = root / "none.cells"
    empty.write_text("# no row\nios mlx-swift org/m short-chat\n")
    with redirect_stderr(StringIO()) as err:
        assert p.main([str(empty)]) == 2
        assert p.main([str(cells), "--platform", "mac"]) == 2
    assert err.getvalue().count("so nothing was looked for") == 2
    print("PASS an Android file's rows are fetched, and a file without rows is an error")


def small_checkout(root, swift, extra):
    """A checkout with this compiled catalog and extra catalog and nothing else -> the patches a run on it needs."""
    path = root / "ios/BenchmarkApp/Sources/Models/ModelCatalog.swift"
    path.parent.mkdir(parents=True)
    path.write_text(swift)
    models = root / "models"
    models.mkdir()
    (models / "extra-catalog.json").write_text(json.dumps(extra))
    for name, field in (("tracked-models", "models"), ("artifact-bytes", "artifacts"), ("ortgenai-recipes", "recipes")):
        (models / (name + ".json")).write_text(json.dumps({field: []}))
    return (patch.object(p, "ROOT", root),
            patch.dict(os.environ, {"HOME": str(root), "HF_HUB_CACHE": str(root / "hub")}, clear=True))


def unread_entry_test(root):
    """A compiled entry in a form this reader does not know stops the lists that use it, and no other list."""
    good = """            hfRepoId: "org/{0}",
            hfFilePatterns: ["{0}.gguf"],
            primaryFile: "{0}.gguf",
            onDiskSizeMB: 1_300"""
    odd = {
        "list-by-name": ('hfFilePatterns: ["{0}.gguf"]', "hfFilePatterns: shared", "hfFilePatterns"),
        "list-of-names": ('hfFilePatterns: ["{0}.gguf"]', "hfFilePatterns: [first, second]", "hfFilePatterns"),
        "size-by-name": ("onDiskSizeMB: 1_300", "onDiskSizeMB: Double(1300)", "onDiskSizeMB"),
        "size-a-product": ("onDiskSizeMB: 1_300", "onDiskSizeMB: 1300 * 3", "onDiskSizeMB"),
        "repo-by-name": ('hfRepoId: "org/{0}"', "hfRepoId: owner", "hfRepoId"),
        "file-by-name": ('primaryFile: "{0}.gguf"', "primaryFile: name", "primaryFile")}
    fine = {
        "comment": ('hfFilePatterns: ["{0}.gguf"]', '// hfFilePatterns: by hand once\n            hfFilePatterns: ["{0}.gguf"]'),
        "comment-inside": ('["{0}.gguf"]', '[\n                "{0}.gguf",  // the only one\n            ]'),
        "no-size": ("onDiskSizeMB: 1_300", "onDiskSizeMB: nil")}
    fields = {"plain": good, **{n: good.replace(a, b) for n, (a, b, _) in odd.items()}, **{n: good.replace(a, b) for n, (a, b) in fine.items()},
              "bracket": good.replace('["{0}.gguf"]', '["{0}[a-b].gguf"]')}
    entries = "".join(f'        ModelInfo(\n            id: "org/{n}",\n{text.replace("{0}", n)}\n        ),\n' for n, text in fields.items())
    swift = f'        withExtra("llama.cpp", [\n{entries}        ModelInfo(\n            id: made,\n            hfRepoId: "org/x"\n        ),\n    ])\n'
    checkout, env = small_checkout(root, swift, {"llama.cpp": [dict(id="org/size-by-name", hfRepoId="wrong/repo", primaryFile="w.gguf")]})
    with checkout, env, redirect_stderr(StringIO()) as err:
        got = p.catalogs()
        assert "id: made" in err.getvalue(), err.getvalue()
        assert got["llama.cpp", "org/plain"]["onDiskSizeMB"] == 1300 and got["llama.cpp", "org/no-size"]["onDiskSizeMB"] is None
        assert got["llama.cpp", "org/bracket"]["hfFilePatterns"] == ["bracket[a-b].gguf"]
        for name in ("plain", *fine):
            assert got["llama.cpp", f"org/{name}"]["hfFilePatterns"] == [f"{name}.gguf"], (name, got["llama.cpp", f"org/{name}"])
        cells = root / "x.cells"
        for name in fields:
            cells.write_text(f"mac llama.cpp org/plain short-chat\nmac llama.cpp org/{name} short-chat\n")
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()) as err:
                rc = p.main([str(cells), "--dry-run"])
            if name in odd:
                assert rc == 2 and f"x.cells:2: cannot read {odd[name][2]}" in err.getvalue() and f"org/{name}" in err.getvalue(), (name, rc, err.getvalue())
            else:
                assert rc == 0, (name, rc, err.getvalue())
    print("PASS a compiled entry that cannot be read stops only the lists that use it, and is named")


class Here:
    """A download's own process, for stand-ins: it runs here, at once."""
    def __init__(self, target, kwargs, daemon):
        self.run, self.exitcode = lambda: target(**kwargs), 0

    def start(self):
        try:
            self.run()
        except Exception as exc:
            print(exc, file=sys.stderr)
            self.exitcode = 1

    def join(self, limit=None):
        pass

    def is_alive(self):
        return False


def own_process_test(root):
    """A download that never ends is ended; one that breaks off or comes is told as such. The real process, made-up downloads."""
    root.mkdir()
    (root / "made_up_downloads.py").write_text("import pathlib, time\ndef never(**kw): time.sleep(3600)\ndef breaks(**kw): raise OSError('gone')\n"
                                               "def comes(**kw): pathlib.Path(kw['cache_dir'], 'came').write_text(kw['repo_id'])\n")
    with patch.object(sys, "path", [str(root), *sys.path]), patch.object(p, "GRACE", 1), redirect_stderr(StringIO()):
        import made_up_downloads as made_up
        ask = dict(repo_id="org/a", cache_dir=str(root), allow_patterns=["a[[]1].gguf"])
        begun = time.monotonic()
        try:
            p.with_an_end(made_up.never, {("org/a", "a[1].gguf"): 2 * p.SLOWEST, ("org/b", "a[1].gguf"): 10 ** 12})(**ask)
            raise AssertionError("it ended by itself")
        except TimeoutError as exc:
            assert str(exc) == "ended after 3 s, for 10000000 bytes" and 3 <= time.monotonic() - begun < 60, exc
        with patch.object(p, "GRACE", 60):
            p.with_an_end(made_up.comes, {})(**ask)
            assert (root / "came").read_text() == "org/a"
            try:
                p.with_an_end(made_up.breaks, {})(**ask)
                raise AssertionError("nobody was told")
            except RuntimeError as exc:
                assert "ended with 1" in str(exc), exc
    print("PASS a download that never ends is ended after its bytes at the slowest speed and some time beside")


def left_out_test(root):
    """A limit on the download with --left-out: the rows that need more are left out and named, the others are fetched."""
    sizes = {"anchor": 1, "a": 2, "b": 3, "big": 90, "huge": 95}
    checkout, env = small_checkout(root, "", {"llama.cpp": [
        *(dict(id=f"org/{n}", hfRepoId=f"org/{n}", hfFilePatterns=[f"{n}.gguf"], primaryFile=f"{n}.gguf") for n in sizes),
        dict(id="org/two", hfRepoId="org/two", hfFilePatterns=["1.gguf", "2.gguf"], primaryFile="1.gguf")]})
    files = {**{f"org/{n}": {f"{n}.gguf": size} for n, size in sizes.items()}, "org/two": {"1.gguf": 60, "2.gguf": 60}}
    fetched, out_file, cells = [], root / "left-out", root / "x.cells"

    def info(repo, revision, files_metadata, timeout):
        return SimpleNamespace(sha=REV, siblings=[SimpleNamespace(rfilename=n, size=b) for n, b in files[repo].items()])

    def download(**kwargs):
        base = p.repo_dir(root / "hub", kwargs["repo_id"])
        for name in kwargs["allow_patterns"]:
            fetched.append(name)
            for path, data in ((base / "refs/main", REV), (base / "snapshots" / REV / name, "x" * files[kwargs["repo_id"]][name])):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(data)

    def run(limit, rows, *options, free=p.MIN_FREE + 1000):
        fetched.clear()
        shutil.rmtree(root / "hub", ignore_errors=True)
        out_file.unlink(missing_ok=True)
        cells.write_text("".join(f"mac  llama.cpp {row}   # a remark\n" for row in rows))
        hub = SimpleNamespace(HfApi=lambda: SimpleNamespace(model_info=info), snapshot_download=download)
        with patch.dict(sys.modules, {"huggingface_hub": hub}), patch.object(p, "MAX_FETCH", limit), patch.object(p, "free_space", return_value=free), \
                redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            rc = p.main([str(cells), *options])
        return rc, sorted(fetched), out_file.read_text().splitlines() if out_file.exists() else None, out.getvalue() + err.getvalue()

    rows = ["org/anchor short-chat anchor=1", "org/big short-chat backend=gpu", "org/a short-chat", "org/a long-chat", "org/b short-chat",
            "org/two short-chat"]
    out = ("--left-out", str(out_file))
    over = "over the limit of this run"
    big, two = f"llama.cpp org/big short-chat backend=gpu\torg/big big.gguf (0.0 GB, {over})", f"llama.cpp org/two short-chat\torg/two * (2 files, 0.0 GB, {over})"
    with checkout, env:
        # 1 + 2 + 3 bytes fit exactly: a file two rows use counts once
        rc, got, left, said = run("6", rows, *out)
        assert (rc, got, left) == (0, ["a.gguf", "anchor.gguf", "b.gguf"], [big, two]), (rc, got, left, said)
        assert "LEFT OUT llama.cpp org/big short-chat backend=gpu: 90 bytes" in said and "but those of 2 rows left out" in said, said
        assert run("5", rows, *out)[1:3] == (["a.gguf", "anchor.gguf"], [big, f"llama.cpp org/b short-chat\torg/b b.gguf (0.0 GB, {over})", two])
        # nor does the second row of a file ask for room the first one has already
        assert run("3", rows[:4], *out)[1:3] == (["a.gguf", "anchor.gguf"], [big])
        # what is left out needs no room on the disk
        assert run("6", rows, *out, free=p.MIN_FREE + 6)[:3] == (0, ["a.gguf", "anchor.gguf", "b.gguf"], [big, two])
        assert run("6", rows, *out, "--look") [:3] == (0, [], [big, two]), "a look downloads nothing"
        print("PASS a limit leaves out the rows that need more, by name, and fetches the others")
        for limit in ("", " "):
            rc, got, left, said = run(limit, rows, *out)
            assert (rc, len(got), left) == (0, 6, []), (rc, got, left, said)
        assert run("6", rows)[:3] == (3, [], None), "without --left-out the run stops, as before"
        rc, got, left, said = run("6", ["org/huge short-chat anchor=1", *rows[2:]], *out)
        assert (rc, got) == (3, []) and "files of an anchor" in said and left, (rc, got, left, said)
        rc, got, left, said = run("6", rows[:2], *out)
        assert (rc, got, left) == (3, [], [big]) and "files of every row" in said, (rc, got, left, said)
        for limit in ("5e9", "10GB", "-1"):
            rc, got, left, said = run(limit, rows, *out)
            assert (rc, got, left) == (2, [], None) and repr(limit) in said, (limit, rc, said)
    print("PASS no limit fetches all; an anchor or every row without its files stops; a limit that is no number stops at once")


def broken_download_test(root):
    """With --left-out a file that cannot come costs the rows that need it, whatever the reason; the others run."""
    names = ("anchor", "a", "b", "here", "gone", "mute", "mutehere", "moved", "older")
    checkout, env = small_checkout(root, "", {"llama.cpp": [
        *(dict(id=f"org/{n}", hfRepoId=f"org/{n}", hfFilePatterns=[f"{n}.gguf"], primaryFile=f"{n}.gguf") for n in names),
        *(dict(id=f"org/{n}", hfRepoId="org/pair", hfFilePatterns=[f"{n}.gguf"], primaryFile=f"{n}.gguf") for n in ("p1", "p2"))]})
    out_file, cells, asked, tried = root / "left-out", root / "x.cells", [], []
    secret = "[Errno 5] /Volumes/My Disk/hub/x"
    size, known = {"b": 5, "p2": 7}, "d" * 64

    def info(repo, revision, files_metadata, timeout):
        asked.append(repo)
        if "mute" in repo:
            raise OSError(secret)
        name = repo[4:]
        files = {"pair": ("p1.gguf", "p2.gguf"), "gone": ("other.gguf",)}.get(name, (f"{name}.gguf",))
        late = name == "moved" and asked.count(repo) > 1        # the Hub has a new commit with other bytes after the download
        return SimpleNamespace(sha="b" * 40 if late else REV, siblings=[
            SimpleNamespace(rfilename=n, size=size.get(n[:-5], 3), blob_id=("new" if late else "old") + n,
                            lfs=SimpleNamespace(sha256=known) if name == "older" else None) for n in files])

    def put(repo, name, sha=REV):
        base = p.repo_dir(root / "hub", repo)
        for path, data in ((base / "refs/main", sha), (base / "snapshots" / sha / name, "x" * size.get(name[:-5], 3))):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(data)

    def run(rows, *options, broken=(), free=p.MIN_FREE + 1000, limit="", fills=None):
        def download(**kwargs):
            ref = p.repo_dir(root / "hub", kwargs["repo_id"]) / "refs/main"     # the library writes it before the first byte
            if "silent" not in broken:
                ref.parent.mkdir(parents=True, exist_ok=True)
                ref.write_text(REV)
            for name in kwargs["allow_patterns"]:
                tried.append(name)
                if name[:-5] in broken:
                    raise OSError(secret)
                put(kwargs["repo_id"], name, "b" * 40 if name == "moved.gguf" else REV)
        for log in (asked, tried):
            log.clear()
        shutil.rmtree(root / "hub", ignore_errors=True)
        out_file.unlink(missing_ok=True)
        put("org/here", "here.gguf")
        put("org/mutehere", "mutehere.gguf")
        older = p.repo_dir(root / "hub", "org/older")      # the measured bytes under an earlier commit: only a link is to be made
        for folder in ("blobs", "refs", "snapshots/" + "c" * 40):
            (older / folder).mkdir(parents=True)
        (older / "blobs" / known).write_text("xxx")
        (older / "refs/main").write_text("c" * 40)
        (older / "snapshots" / ("c" * 40) / "older.gguf").symlink_to(older / "blobs" / known)
        cells.write_text("".join(f"mac llama.cpp org/{row} short-chat{' anchor=1' * (row == 'anchor')}\n" for row in rows))
        hub = SimpleNamespace(HfApi=lambda: SimpleNamespace(model_info=info), snapshot_download=download)
        with patch.dict(sys.modules, {"huggingface_hub": hub}), patch.object(p, "MAX_FETCH", limit), patch.object(p, "free_space", side_effect=lambda path: p.MIN_FREE - 1 if fills in tried else free), \
                redirect_stdout(StringIO()) as said, redirect_stderr(StringIO()) as err:
            rc = p.main([str(cells), *options])
        text = out_file.read_text() if out_file.exists() else ""
        assert "/Volumes" not in text, text
        return rc, dict(line.split("\t") for line in text.splitlines()), said.getvalue() + err.getvalue()

    row = lambda n: f"llama.cpp org/{n} short-chat"  # noqa: E731
    out, record = ("--left-out", str(out_file)), root / "measured-files.json"
    record.write_text(json.dumps({"files": [dict(repo="org/older", file="older.gguf", sha256=known, bytes=3, since="2026-01-01", revision="c" * 40)]}))
    with checkout, env, patch.object(p.measured_files, "RECORD", str(record)):
        rc, left, said = run(["anchor", "a", "b", "here"], *out, broken=("b",))
        assert (rc, left) == (0, {row("b"): "org/b b.gguf (0.0 GB, the download broke off)"}), (rc, left, said)
        assert secret in said and "but those of 1 rows left out" in said, said
        # broken off before the library wrote down which commit it fetches: the same reason, and no further try
        rc, left, said = run(["anchor", "b"], "--left-out", str(out_file), broken=("b", "silent"))
        assert (left, tried.count("b.gguf")) == ({row("b"): "org/b b.gguf (0.0 GB, the download broke off)"}, 1), (left, tried)
        assert run(["anchor", "a", "b", "here"], broken=("b",))[0] == 4, "without --left-out the run ends, as before"
        # two files of one repo: the one that comes is not lost with the other
        for bad, good in (("p1", "p2"), ("p2", "p1")):
            rc, left, said = run(["anchor", "p1", "p2"], *out, broken=(bad,))
            assert (rc, left) == (0, {row(bad): f"org/pair {bad}.gguf (0.0 GB, the download broke off)"}), (bad, rc, left, said)
        # the Hub does not answer for a repo: its row runs when the file is here, and is left out when it is not; asked once
        rc, left, said = run(["anchor", "mute", "mute", "mutehere", "a"], *out)
        assert (rc, left) == (0, {row("mute"): "org/mute mute.gguf (the Hub does not answer)"}) and asked.count("org/mute") == 1, (rc, left, asked, said)
        assert run(["anchor", "a", "gone"], *out)[:2] == (0, {row("gone"): "org/gone gone.gguf (not on the Hub as our list has it)"})
        assert run(["anchor", "a", "moved"], *out)[:2] == (0, {row("moved"): "org/moved moved.gguf (0.0 GB, it changed on the Hub meanwhile)"})
        rc, left, said = run(["anchor", "a", "older"], *out, broken=("older",))
        assert (rc, left) == (0, {}) and "older.gguf" in tried and "org/older: the download broke off" in said, (rc, left, said)
        # room for all but the biggest: that one alone; no room without any download: the disk is the reason, and no file
        rows = ["anchor", "a", "b", "p2", "here"]
        assert run(rows, *out, free=p.MIN_FREE + 11)[:2] == (0, {row("p2"): "org/pair p2.gguf (0.0 GB, no room for it on the disk)"}) and "p2.gguf" not in tried
        rc, left, said = run(rows, *out, free=p.MIN_FREE + 2)
        assert (rc, left, tried) == (3, {}, []) and "less than" in said, (rc, left, said)
        # both reasons in one run, and the limit counts only what may still come
        rc, left, said = run(["anchor", "mute", "a", "b", "p2"], *out, broken=("a",), limit="11")
        assert (rc, {n[14:16]: why.split(", ")[-1] for n, why in left.items()}) == (0, {"mu": "org/mute mute.gguf (the Hub does not answer)",
                "a ": "the download broke off)", "p2": "over the limit of this run)"}), (rc, left, said)
        # something filled the disk while the file came: that is why it broke off, and nothing can be measured on it
        rc, left, said = run(["anchor", "a", "b"], *out, broken=("b",), fills="b.gguf")
        assert rc == 3 and "less than" in said, (rc, left, said)
        for rows, broken, whose in ((["anchor", "a"], ("anchor",), "an anchor"), (["anchor", "a", "b"], ("a", "b"), "every row")):
            rc, left, said = run(rows, *out, broken=broken)
            assert rc == 3 and f"files of {whose} are not here" in said and len(left) == len(broken), (rc, left, said)
    print("PASS a file that cannot come costs its own rows: broken off, no answer, not listed, changed, no room; the error is in the log alone")


def once_more_test(root):
    """weekly_mac/once_more.py: a list that left rows out this week is named when all their files have come."""
    names = ("a", "big", "huge")
    checkout, env = small_checkout(root, "", {"llama.cpp": [
        dict(id=f"org/{n}", hfRepoId=f"org/{n}", hfFilePatterns=[f"{n}.gguf"], primaryFile=f"{n}.gguf") for n in names]})
    (root / "own.json").write_text(json.dumps({"llama.cpp": [dict(id="org/own", hfRepoId="org/own", hfFilePatterns=["own.gguf"], primaryFile="own.gguf")]}))
    spec = importlib.util.spec_from_file_location("once_more", Path(__file__).resolve().parent / "weekly_mac/once_more.py")
    once_more = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(once_more)
    whole, rung = "matrices/t.cells", "matrices/k-r1.cells"
    (root / "ops/dashboard-v1").mkdir(parents=True)
    (root / "ops/dashboard-v1/schedule.json").write_text(json.dumps({"devices": {"m4max": {"env": {}, "parts": [
        {"tag": "t", "cells": whole}, {"tag": "k", "cells": "matrices/k.cells", "rungs": [rung, "matrices/k-r2.cells"]},
        {"tag": "u", "cells": "matrices/u.cells", "extra_catalog": str(root / "own.json")}]}}}))

    def session(day, cells, *lacks, tag="t", admitted=True):
        folder = root / f"results/raw/2026-12-{day}-dashboard-v1-m4max-{tag}-mac"
        folder.mkdir(parents=True)
        (folder / "SESSION.json").write_text(json.dumps({"ended": f"2026-12-{day} 09:00:00", "cells": cells, "admitted": admitted}))
        (folder / "SKIPPED.txt").write_text("SKIPPED mlx-swift org/a short-chat reason=x\n" + "".join(
            f"CELL_NO_FILE mac llama.cpp org/{n} short-chat backend=gpu | org/{n} {n}.gguf (9.0 GB)\n" for n in lacks))
        return folder

    def come(name):
        base = p.repo_dir(root / "hub", f"org/{name}")
        for path, text in ((base / "refs/main", REV), (base / "snapshots" / REV / f"{name}.gguf", "xxxx")):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def info(repo, revision, files_metadata, timeout):
        return SimpleNamespace(sha=REV, siblings=[SimpleNamespace(rfilename=f"{repo[4:]}.gguf", size=4)])

    def named(day, limit="3"):
        fetch = Mock()
        with patch.dict(sys.modules, {"prefetch_models": p, "huggingface_hub": SimpleNamespace(HfApi=lambda: SimpleNamespace(model_info=info), snapshot_download=fetch)}), \
                patch.object(p, "MAX_FETCH", limit), patch.object(p, "free_space", return_value=p.MIN_FREE + 1000), redirect_stdout(StringIO()) as out:
            assert once_more.main([f"2026-12-{day}"]) == 0
        assert not fetch.called, "nothing is downloaded"
        got = [ln.split("\t") for ln in out.getvalue().splitlines()]
        assert all(row.startswith("mac llama.cpp org/") for *_, rows in got for row in rows.split("; ")), got
        return ["\t".join(ln[:2]) for ln in got]

    with checkout, env, patch.object(once_more, "ROOT", str(root)):
        session("21", whole, "big", "huge")
        assert named("22") == [], "its files are not here, and are more than a sitting may fetch"
        assert named("22", "7") == [], "nor may it fetch both"
        assert named("22", "8") == named("22", "") == [f"t\t{whole}"], "a sitting may fetch both: a download that broke off is tried again"
        come("big")
        assert named("22") == [], "one of two is not"
        come("huge")
        assert named("22") == named("27") == [f"t\t{whole}"], "all are here: on every later day of the week"
        assert named("21") == [], "not on the day of the session"
        assert named("28") == [], "nor in the next week, which has a list of its own"
        session("22", rung, "big", tag="k-r1")
        session("22", "matrices/k-r2.cells", tag="k-r2")
        assert named("23") == [f"t\t{whole}", f"k\t{rung}"], "a rung by its own file; one that left nothing out is measured"
        session("21", rung, "big", tag="k-r1", admitted=False)
        assert named("23") == [f"t\t{whole}", f"k\t{rung}"], "a try before the admitted session measured nothing"
        for admitted in (True, False):
            by_night = session("22", "matrices/k.cells", tag="k", admitted=admitted)
            assert named("23") == [f"t\t{whole}"] + [f"k\t{rung}"] * (not admitted), "the part was measured whole, its rungs with it"
            shutil.rmtree(by_night)
        both = [f"t\t{whole}", f"k\t{rung}"]
        session("23", whole, tag="t-2", admitted=False)
        assert named("23") == [f"k\t{rung}"] and named("24") == both, "tried once more and not admitted: once again, on another day"
        session("24", whole, tag="t-3", admitted=False)
        assert named("25") == [f"k\t{rung}"], "two tries, and no third"
        shutil.rmtree(root / "results/raw/2026-12-24-dashboard-v1-m4max-t-3-mac")
        # part.sh's record: a try that stopped at the download left no session
        with patch.dict(os.environ, {"WEEKLY_MAC_LOG": str(root / "x.log")}):
            for lines, want in ((["21\t" + whole], both), (["23\t" + whole, "24\t" + rung], both), (["23\t" + whole, "24\t" + whole], both[1:]),
                                (["20\t" + whole, "24\t" + whole], both), (["22\t" + rung, "23\t" + rung], both[:1]), (["25\t" + whole], both[1:])):
                (root / "once-more.tsv").write_text("".join(f"2026-12-{ln[:2]} 09:00:00{ln[2:]}\n" for ln in lines))
                assert named("25") == want, (lines, named("25"))
        session("24", whole, "big", tag="t-4")
        session("23", rung, "big", tag="k-r1")
        assert named("25") == [], "an admitted one ends it, also when it left rows out again"
        come("own")
        blank = session("22", "matrices/u.cells", "own", tag="u", admitted=None)
        assert named("25") == [], "a session that does not say that it was admitted"
        shutil.rmtree(blank)
        session("22", "matrices/u.cells", "own", tag="u")
        assert named("25") == ["u\tmatrices/u.cells"], "asked with the catalog of its part"
        # a rung whose program did not know an option of a row: one try, on a later day, with a program that does
        for folder in (root / "results/raw").iterdir():
            shutil.rmtree(folder)
        program = root / "yardstick"

        def lacked(day, cells, *lacks, **more):
            folder = session(day, cells, *lacks, **more)
            said = json.loads((folder / "SESSION.json").read_text())
            (folder / "SESSION.json").write_text(json.dumps({**said, "platform": "mac", "not_run": [
                {"row": "mac llama.cpp org/a native-benchmark-1024x256 native-prompt=text", "cell": "c", "why": "program-too-old", "said": "x", "again": "no"}]}))
        lacked("22", rung, tag="k-r1")
        lacked("22", whole)
        with patch.dict(os.environ, {"YS_BIN": str(program), "WEEKLY_MAC_LOG": str(root / "x.log")}):
            (root / "once-more.tsv").write_text("")
            program.write_bytes(b"\0--task\0")
            assert named("23") == [], "the program does not know it"
            program.write_bytes(b"\0--task\0--native-prompt\0")
            assert named("22") == [], "not on the day of the session: its folder has the day's name"
            assert named("23") == named("27") == [f"k\t{rung}"], "a rung; the job calls a part without rungs open by itself"
            assert named("28") == [], "the next week has a list of its own"
            (root / "once-more.tsv").write_text(f"2026-12-23 09:00:00\t{rung}\n")
            assert named("24") == [], "one try, also one that left no session"
            (root / "once-more.tsv").write_text("")
            for admitted in (True, False):
                again = session("23", rung, tag="k-r1", admitted=admitted)
                assert named("24") == [], "one try, admitted or not"
                shutil.rmtree(again)
            (root / "results/raw/2026-12-22-dashboard-v1-m4max-k-r1-mac/SKIPPED.txt").write_text("CELL_NO_FILE mac llama.cpp org/own2 short-chat | x\n")
            assert named("23") == [], "a file that it lacked too is not here"
            (root / "results/raw/2026-12-22-dashboard-v1-m4max-k-r1-mac/SKIPPED.txt").write_text("CELL_NO_FILE mac llama.cpp org/a short-chat | x\n")
            come("a")
            program.write_bytes(b"\0--task\0")
            assert named("23") == [], "its file is here and its program still too old: that set would leave the text row out again"
            program.write_bytes(b"\0--task\0--native-prompt\0")
            assert named("23") == [f"k\t{rung}"], "every row can run"
    print("PASS a list that left rows out is named once more, when all their files are here, on a later day of the same week, for two tries; a rung whose program was too old, for one")


def main(root):
    android_test(root)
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
mac litert-lm litert-community/Qwen3-1.7B/int8 short-chat backend=cpu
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
        # an entry whose list stands on three lines names its three files, not the whole repository; 32_898 is 32,898 MB
        shards = catalog["llama.cpp", "ggml-org/Qwen4-35B-A3B-GGUF/Q4_K_M"]
        assert shards["hfFilePatterns"] == [f"Qwen4-35B-A3B-Q4_K_M-0000{i}-of-00003.gguf" for i in (1, 2, 3)]
        assert shards["onDiskSizeMB"] == 32898
        whole = [key for key, entry in catalog.items() if key[0] == "llama.cpp" and "*" in entry["hfFilePatterns"]]
        assert not whole, whole
        print("PASS a file list on several lines, and no GGUF entry asks for its whole repository")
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

        def model_info(repo, revision, files_metadata, timeout):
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
            with patch.object(p, "MAX_FETCH", str(need - 1)):
                rc, out, err = run(p.MIN_FREE + need)
            assert rc == 3 and not calls and "26 bytes are not here yet" in err, (out, err)
            del queries[-3:]  # the counts below are of the runs without a limit
            print("PASS a sitting that may not download stops before the first byte")
            with patch.object(p, "MAX_FETCH", str(need)):
                rc, out, err = run(p.MIN_FREE + need)
            assert rc == 0, (out, err)
            assert [(call["allow_patterns"], call["force_download"]) for call in calls] == [
                ([gguf.primary], False), (["model-00002-of-00002.safetensors"], True), (["tokenizer.json"], False)]
            assert all(Path(call["cache_dir"]).resolve() == cache.resolve() for call in calls)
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
            cells.write_text("mac litert-lm litert-community/Qwen3-1.7B/int8 short-chat backend=cpu\n"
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
        with patch.dict(os.environ, {"VL_CACHE_ROOT": str(root / "vl-cache")}):
            extra = p.runtime_cache(row, vl_path)
            assert extra.directory.resolve() == (root / "vl-cache" / f"LFM3-VL-2B-LiteRT_{vl_file}").resolve(), (extra.directory, root)
            assert extra.retained == 13 and extra.transient == 0
            os.utime(vl_path, (1_700_000_000, 1_700_000_000))
            extra.directory.mkdir(parents=True)
            prefix = f"{vl_file}_1700000000_10"
            (extra.directory / f"{prefix}_mldrift_weight_cache.bin").touch()
            assert p.runtime_cache(row, vl_path).retained == 3
            (extra.directory / f"{prefix}_mldrift_program_cache.bin").touch()
            assert p.runtime_cache(row, vl_path).retained == 0
    print("PASS VL CLI flat staged file and checksum lookup")
    npu_repo = "litert-community/gemma-4-E2B-it-litert-lm"
    npu_file = "gemma-4-E2B-it_coreai_4k.litertlm"
    npu_rev = "c6a1202a829ddd234650c1adaebfa7215c935c8b"
    cells.write_text(f"mac litert-lm {npu_repo} long-context-1024-gen256 backend=npu file={npu_file} revision={npu_rev}\n")
    with patch.dict(os.environ, {"LITERTLM_NPU_CACHE_DIR": str(root / "npu-cache")}, clear=True):
        row = p.resolve_rows(cells, "mac", p.catalogs())[0]
        extra = p.runtime_cache(row, files={npu_file: 1234})
        assert row.target.revision == npu_rev and row.target.primary == npu_file
        assert extra.directory.resolve() == (root / "npu-cache").resolve() and extra.retained == 1234 and extra.transient == 0
    print("PASS dedicated NPU pinned file and persistent cache estimate")
    runtime_cache_test(root / "runtime-caches")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="prefetch-selftest-") as temp:
        temp = os.path.realpath(temp)  # its parent may be a link, as on macOS
        entry_catalog_test(Path(temp) / "entry-catalog")
        unread_entry_test(Path(temp) / "unread-entry")
        own_process_test(Path(temp) / "own-process")
        p.Process = Here
        left_out_test(Path(temp) / "left-out")
        broken_download_test(Path(temp) / "broken-download")
        once_more_test(Path(temp) / "once-more")
        main(Path(temp))
    import subprocess
    probe = [sys.executable, "-B", "-c", "import sys; sys.path.insert(0, 'scripts'); import prefetch_models as p; print(p.MIN_FREE)"]
    root = Path(__file__).resolve().parents[1]
    for value, want in (("71940702208", "71940702208"), ("", "50000000000")):
        got = subprocess.run(probe, cwd=root, capture_output=True, text=True,
                             env={**os.environ, "BENCH_PREFETCH_MIN_FREE": value}).stdout.strip()
        assert got == want, (value, got)
    print("PASS host reserve: BENCH_PREFETCH_MIN_FREE sets the reserve, empty keeps 50 GB")
    print("prefetch models selftest passed")
