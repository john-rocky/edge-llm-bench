"""Offline checks with the example engine and in-memory web responses."""
import contextlib
import errno
import hashlib
import io
import json
import os
import runpy
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import DEFAULT, patch
from urllib.error import HTTPError

import engines
import read_lists
import releases as r

BUILDER = Path(__file__).with_name("standin") / "release.py"
HERE = r.platform_here()
PHONE = "android-arm64"


def response(data):
    stream = io.BytesIO(data if isinstance(data, bytes) else json.dumps(data).encode())
    stream.headers = {}
    return stream


def executorch(files, backend, library=b"metal", tag="v1.7.0", omit=None):
    """Two Mac packages with the same version and different programs."""
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as archive:
        parts = {"llama_main": backend.encode()}
        if tag != "v1.6.0": parts["et_llama_passes"] = backend.encode()
        if backend == "xnnpack":
            parts["gemma4_e2e_runner"] = b"gemma4"
            if tag == "v1.7.0": parts["et_gemma4_passes"] = b"passes"
        if backend == "mlx" and library is not None: parts["mlx.metallib"] = library
        for name, content in parts.items():
            if name == omit: continue
            member = tarfile.TarInfo("package/" + name)
            member.mode, member.size = 0o755, len(content)
            archive.addfile(member, io.BytesIO(content))
    name = f"executorch-{tag}-macos-arm64-{backend}.tar.gz"
    url = "https://github.com/" + name
    files[url] = data.getvalue()
    asset = dict(name=name, browser_download_url=url, size=len(files[url]),
                 digest="sha256:" + hashlib.sha256(files[url]).hexdigest())
    return dict(tag_name="macos-executorch-" + tag + ("-mlx" if backend == "mlx" else ""),
                published_at="2026-12-01T00:00:00Z", assets=[asset])


class Releases(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()      # a Mac keeps temporary files behind a link
        self.index = self.root / "releases.json"
        self.cache = self.root / "cache"
        env = patch.dict(os.environ, BENCH_CACHE=str(self.cache), BENCH_MINE=str(self.root / "lists"), GITHUB_TOKEN="", GH_TOKEN="")
        env.start()
        self.addCleanup(env.stop)
        self.entry = dict(id="example-engine", releases=self.index.as_uri(),
                          version=dict(run=[sys.executable, "{program}", "--version"],
                                       read=r"example-engine (\S+)"),
                          programs={p: dict(archive="example-engine-{release}-" + p + ".*",
                                            program="engine.py") for p in (HERE, PHONE)})

    def publish(self, name="v1", *options):
        targets = ",".join(dict.fromkeys((HERE, PHONE, "mac-arm64", "windows-x64")))
        args = [str(BUILDER), name, str(self.root), "--platforms", targets, *options]
        with patch.object(sys, "argv", args):
            runpy.run_path(str(BUILDER), run_name="__main__")
        return json.loads(self.index.read_text(encoding="utf-8"))

    def write(self, rows):
        self.index.write_text(json.dumps(rows), encoding="utf-8")

    def fetch(self, name="v1", platform=HERE):
        return r.fetch(self.entry, name, platform)

    def test_executorch_packages(self):
        entries = read_lists.read(Path(__file__).with_name("lists"))["runtimes"]
        cpu, gpu = entries["executorch"], entries["executorch-mlx"]
        files, host = {}, "mac-arm64"
        xnn, mlx = (executorch(files, backend) for backend in ("xnnpack", "mlx"))
        for rows in ([xnn], [mlx], [mlx, xnn], [xnn, mlx]):
            with self.subTest(rows=[row["tag_name"] for row in rows]), patch.object(r, "urlopen", return_value=response(rows)), r.one_run():
                for entry, own in ((cpu, xnn), (gpu, mlx)):
                    page = r.catalog(entry)
                    if own not in rows:
                        self.assertFalse(page)
                        self.assertIsNone(r.named(entry, "v1.7.0"))
                    else:
                        self.assertEqual(["v1.7.0"], list(page))
                        self.assertEqual([own["assets"][0]["name"]], [a[0] for a in page["v1.7.0"][1]])
                        self.assertTrue(r.there(entry, page["v1.7.0"], host))
        self.assertNotEqual(r.slot(cpu, "v1.7.0", host), r.slot(gpu, "v1.7.0", host))
        with patch.object(r, "urlopen", return_value=response([xnn])):
            self.assertEqual(("no release yet",), r.check({"gpu": gpu}, host)["gpu"])

    def test_qwen_archive_requires_llama_main(self):
        cpu = read_lists.read(Path(__file__).with_name("lists"))["runtimes"]["executorch"]
        host, tag = "mac-arm64", "v1.7.0"
        entry = engines.for_file(engines.on(cpu, host), {"from":"Qwen3.pte"}, tag)
        files = {}
        row = executorch(files, "xnnpack", omit="llama_main")
        with patch.object(r, "urlopen", side_effect=[response([row]), response(next(iter(files.values())))]):
            with self.assertRaisesRegex(r.BadRelease, "llama_main"):
                r.fetch(entry, tag, host)

    def test_executorch_checks_the_archive_and_library(self):
        entry = read_lists.read(Path(__file__).with_name("lists"))["runtimes"]["executorch-mlx"]
        files, host = {}, "mac-arm64"
        for library in (b"metal", None, b""):
            row = executorch(files, "mlx", library)
            if library: row["assets"][0]["digest"] = "sha256:" + "0" * 64
            with self.subTest(library=library), patch.object(r, "urlopen", side_effect=[response([row]), response(next(iter(files.values())))]):
                with self.assertRaisesRegex(r.BadRelease, "SHA-256" if library else "mlx.metallib"):
                    r.fetch(entry, None, host, again=True)
                self.assertFalse(r.is_here(entry, "v1.7.0", host))
        row = executorch(files, "mlx")
        with patch.object(r, "urlopen", side_effect=[response([row]), response(next(iter(files.values())))]):
            folder = r.fetch(entry, None, host, again=True)
        self.assertTrue(r.is_here(entry, "v1.7.0", host))
        self.assertEqual("hand", (folder.parent / "final").read_text())
        (folder / "mlx.metallib").write_bytes(b"other")
        program = folder / "et_llama_passes"
        program.chmod(0o644)
        if os.name!="nt": self.assertFalse(r.installed_finals(entry, host))
        program.chmod(0o755)
        program.write_bytes(b"")
        self.assertFalse(r.is_here(entry, "v1.7.0", host))
        program.write_bytes(b"mlx")
        self.assertTrue(r.installed_finals(entry, host))
        (folder / "mlx.metallib").unlink()
        self.assertFalse(r.is_here(entry, "v1.7.0", host))

    def test_optional_pages(self):
        book = read_lists.read(Path(__file__).with_name("lists"))
        name, host, files = "executorch-mlx", "mac-arm64", {}
        gpu, cpu = book["runtimes"][name], book["runtimes"]["executorch"]
        row = executorch(files, "mlx")
        first = [dict(tag_name="other")]*98 + [executorch(files, "xnnpack"), executorch(files, "mlx", tag="v1.8.0")]
        first[-1]["assets"][0]["state"] = "starter"
        for early in (False, True):
            first[-1].update(prerelease=early)
            with patch.object(r, "request", side_effect=[first,[row]]):
                self.assertEqual("v1.7.0", r.check({name:gpu}, host)[name][0])
            with patch.object(r, "request", side_effect=[first,[row]]):
                self.assertEqual(["v1.7.0"], [v.name for v in r.known(gpu,None,host) if v.there])
        def down(url):
            if "&page=2" in url: raise OSError("second page unavailable")
            return first
        book["runtimes"] = {name:gpu, "executorch":cpu}
        with patch.object(read_lists,"read",return_value=book), patch.object(sys,"argv",["releases.py","check","--platform",host]), \
                contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()) as out:
            with patch.object(r, "request", down): self.assertEqual(0,r.main())
            self.assertIn("second page unavailable",err.getvalue())
            self.assertIn("executorch v1.7.0",out.getvalue())
            with patch.object(r, "request", side_effect=OSError("offline")): self.assertEqual(1,r.main())

    def test_optional_installation(self):
        entry = read_lists.read(Path(__file__).with_name("lists"))["runtimes"]["executorch-mlx"]
        host, files = "mac-arm64", {}
        row = executorch(files, "mlx")
        home = r.slot(entry, "v1.7.0", host)
        home.mkdir(parents=True)
        def answer(req, timeout):
            return response(files.get(req.full_url,[row]))
        with patch.object(r,"urlopen",side_effect=answer) as get:
            with r.locked(home/"tries"), self.assertRaises(ValueError):
                r.update(entry,host,"2026-12-01")
            r.update(entry,host,"2026-12-01")
            self.assertEqual(1,get.call_count)
            with patch.object(r.fetch_file,"_room",side_effect=ValueError("full")), self.assertRaisesRegex(ValueError,"full"):
                r.update(entry,host,"2026-12-02")
            self.assertEqual(2,get.call_count)
            with patch.object(r,"unpack",side_effect=r.zlib.error("cut")), self.assertRaisesRegex(r.BadRelease,"cannot be unpacked"):
                r.update(entry,host,"2026-12-03")
            r.update(entry,host,"2026-12-04")
            self.assertEqual("2026-12-04", (home/"final").read_text())
            self.assertTrue(r.installed_finals(entry,host))
            with r.locked(home/"tries"): r.update(entry,host,"2026-12-05")
            self.assertEqual(7,get.call_count)

    def test_what_counts_as_damage(self):
        self.publish()
        folder = self.fetch()
        library, note = folder / ("extra" + (".dll" if os.name == "nt" else ".so")), folder.parent / "worked.json"
        library.write_bytes(b"12345678")
        self.assertFalse(r.damaged(folder))         # it has never worked, so nothing is known
        r.worked(folder)
        (folder / "cache.bin").write_bytes(b"a launch may leave files")
        self.assertFalse(r.damaged(folder))
        for harm in (lambda: library.write_bytes(b"1234"), library.unlink):
            with self.subTest(harm):
                library.write_bytes(b"12345678")
                harm()
                with contextlib.redirect_stderr(io.StringIO()) as err: self.assertTrue(r.damaged(folder))
                self.assertIn(f"{library.name} has changed since", err.getvalue())
                self.assertFalse(folder.exists() or note.exists())
                self.assertEqual(folder, self.fetch())
                library.write_bytes(b"12345678")
                r.worked(folder)
        shutil.rmtree(folder)                       # installed again for a reason of its own: the note told of the files before
        self.fetch()
        self.assertFalse(note.exists() or r.damaged(folder))
        r.worked(folder)
        (folder / "engine.py").unlink()
        (folder / ".code").touch()                  # built here: it has checks of its own
        self.assertFalse(r.damaged(folder))

    def test_a_release_without_one_of_its_builds(self):
        """A publisher can give the plain archive of a release and leave out the one of another build. The sentence names what is missing."""
        spec = dict(archive="engine-{release}-gpu.zip", program="engine")
        for build, what in ((None, "files"), ("opencl", "opencl build")):
            entry = dict(id="engine", releases="github:ORG/engine", programs={"linux-x64": dict(spec, **({"build": build} if build else {}))})
            page = {"v2": (r.describe("v2"), []), "v1": (r.describe("v1"), [("engine-v1-gpu.zip", "https://example.org/a", None, None)])}
            with patch.object(r, "catalog", return_value=page), self.assertRaises(ValueError) as told:
                r.needed(entry, "v2", "linux-x64")
            self.assertEqual(f"v2 has no {what} for linux-x64. Try --release v1.", str(told.exception))

    def test_sources(self):
        for source, url, auth in [
            ("github:ORG/example-engine", "https://api.github.com/repos/ORG/example-engine/releases?per_page=100", True),
            ("https://example.org/list", "https://example.org/list", False)
        ]:
            for key in ("GITHUB_TOKEN", "GH_TOKEN"):
                with self.subTest(source=source, key=key), patch.dict(os.environ, {key: "private"}):
                    with patch.object(r, "urlopen", return_value=response([dict(tag_name="v1")])) as get:
                        self.assertEqual(r.known(dict(releases=source))[0].name, "v1")
                    req = get.call_args.args[0]
                    self.assertEqual(req.full_url, url)
                    self.assertEqual(req.get_header("Authorization"), "Bearer private" if auth else None)
                    self.assertNotIn("Authorization", req.headers)

    def test_pypi(self):
        self.entry["releases"] = "pypi:example-engine"
        self.entry["programs"][HERE]["archive"] = "example-{version}-*.zip"
        file = dict(filename="example-1-any.zip", url="https://example.org/file",
                    digests=dict(sha256="0" * 64), upload_time_iso_8601="2025-01-02T00:00:00Z")
        page = dict(releases={"1": [file], "2": [dict(file, yanked=True)], "3": []})
        with patch.object(r, "urlopen", side_effect=[response(page), response(page), response(b"wrong")]) as get:
            self.assertEqual(r.known(self.entry), [r.Release("1", [1], "2025-01-02", False)])
            self.assertEqual(get.call_args.args[0].full_url, "https://pypi.org/pypi/example-engine/json")
            with self.assertRaisesRegex(ValueError, "Wrong SHA-256 for example-1-any.zip"):
                self.fetch("1")

    def several(self):
        """The engine computes and alpha-run starts it."""
        def up(hour, **more):
            return [dict(filename="any.whl", url="https://example.org/any.whl", digests=dict(sha256="0" * 64), upload_time_iso_8601=hour, **more)]
        self.pages = {
            "alpha": {"1.0": up("2025-01-02T10:00:00Z"), "1.1": up("2025-01-05T10:00:00Z"), "1.2": up("2025-01-18T09:00:00Z")},
            "alpha-run": {"2.0": up("2025-01-01T08:00:00Z"), "2.1": up("2025-01-07T23:59:59.500000Z") + up("2025-01-09T10:00:00Z"),
                          "2.2rc1": up("2025-01-06T10:00:00Z"), "2.2": up("2025-01-08T00:00:01Z"), "2.3": up("2025-01-20T10:00:00Z", yanked=True),
                          "1.9.1": up("2025-01-20T11:00:00Z"), "2.4": up("2025-01-21T00:00:01Z"), "2.5": []}}
        self.entry["releases"] = "pypi:alpha"
        self.entry["programs"][HERE] = dict(python=["alpha", "alpha-run"], program="python")
        (self.root / "lists").mkdir()
        (self.root / "lists/runtimes.jsonl").write_text(json.dumps(dict(self.entry, label="Alpha", kinds=["test"], run=["{program}", "{file}"], reads={"reply":"stdout"})))
        stand = patch.object(r, "urlopen", lambda req, **kw: response(dict(releases=self.pages[req.full_url.split("/")[-2]])))
        stand.start()
        self.addCleanup(stand.stop)
        return self.entry["programs"][HERE]

    def test_the_other_packages(self):
        """Each comes at its highest final version when the second day after the release is over, so the answer is the same on every later day."""
        spec = self.several()
        self.assertEqual(["1.2", "1.1", "1.0"], [v.name for v in r.known(self.entry)])
        self.assertEqual({"1.0": "2.0", "1.1": "2.1", "1.2": "2.3"}, {v.name: r.companions(spec, v.name, v.day)["alpha-run"] for v in r.known(self.entry)})
        del self.pages["alpha-run"]["2.0"]
        with self.assertRaisesRegex(r.BadRelease, "alpha-run had no final version.*alpha 1.0"):
            r.companions(spec, "1.0", "2025-01-02")
        self.assertEqual({}, r.companions(dict(python="alpha-run"), "9", "2025-01-02"))

    def test_a_release_waits_for_its_other_packages(self):
        """Until they are settled the release before is the newest, and nobody can install a set that another computer would not get."""
        self.several()
        midnight = 1737417600      # 2025-01-21 00:00 UTC
        for now, there in ((midnight - 1, False), (midnight, True)):
            with self.subTest(there=there), patch.object(r, "time", lambda: now):
                self.assertEqual([there, True, True], [v.there for v in r.known(self.entry, platform=HERE)])
                self.assertEqual("1.2" if there else "1.1", r.newest(r.catalog(self.entry), self.entry, HERE))
                if there:
                    self.assertTrue(r.needed(self.entry, "1.2", HERE))
                    continue
                with self.assertRaisesRegex(ValueError, "1.2.*settled on 2025-01-21"):
                    r.needed(self.entry, "1.2", HERE)
                with patch.object(subprocess, "run") as start, self.assertRaisesRegex(ValueError, "alpha 1.2.*settled on 2025-01-21"):
                    r.fetch(self.entry, "1.2", HERE)
                start.assert_not_called()

    def test_install_several_packages(self):
        """A folder of an earlier entry has the number of the other package. It is put aside and made anew."""
        def wheel(name, version, requires=""):
            stem = name.replace("-", "_")
            with zipfile.ZipFile(self.root / f"{stem}-{version}-py3-none-any.whl", "w") as z:
                info = f"{stem}-{version}.dist-info/"
                z.writestr(info + "WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
                z.writestr(info + "METADATA", f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n{requires}\n")
                z.writestr(info + "RECORD", "")
        spec = self.several()
        for name, page in self.pages.items():
            for version in page: wheel(name, version, "Requires-Dist: alpha\n" * (name == "alpha-run"))
        wheel("alpha-run", "1.1", "Requires-Dist: alpha\n")
        start, asked = subprocess.run, []
        def without_network(args, **kw):
            """The files of this folder have no hour, and the newer pip would come from the network."""
            asked.append(list(map(str, args[4:])))
            if "pip==26.3.1" in args: return
            if "--uploaded-prior-to" in args: args = args[:(n := args.index("--uploaded-prior-to"))] + args[n+2:]
            return start(args, **kw)
        with patch.object(subprocess, "run", without_network), patch.dict(os.environ, PIP_NO_INDEX="1", PIP_FIND_LINKS=self.root.as_uri(), PIP_DISABLE_PIP_VERSION_CHECK="1"), \
                patch.object(r, "pythons", return_value=[[sys.executable]]), contextlib.redirect_stderr(io.StringIO()) as err:
            before = dict(self.entry, releases="pypi:alpha-run", programs={HERE: dict(python="alpha-run", program="python")})
            self.pages["alpha-run"]["1.1"] = self.pages["alpha-run"]["2.0"]
            folder = r.fetch(before, "1.1", HERE)
            self.assertEqual({"alpha": "1.2", "alpha-run": "1.1"}, r.installed(spec, folder))
            self.assertEqual({}, r.needed(before, "1.1", HERE))
            pin = folder.parent / "requirements.txt"
            pin.write_text("alpha==1.2\nalpha-run==1.1\n", encoding="utf-8")
            self.assertEqual({folder.parent / "alpha", folder.parent / "alpha-run"}, set(r.needed(self.entry, "1.1", HERE)))
            self.assertEqual(folder, r.fetch(self.entry, "1.1", HERE))
            self.assertEqual({"alpha": "1.1", "alpha-run": "2.1"}, r.installed(spec, folder))
            self.assertEqual({}, r.needed(self.entry, "1.1", HERE))
            self.assertIn("holds other packages than those of 1.1", err.getvalue())
            self.assertEqual([["pip==26.3.1"], ["--retries", "2", "--timeout", "30", "alpha==1.1", "alpha-run==2.1", "--uploaded-prior-to", "2025-01-08T00:00:00+00:00"]], asked[-2:])
            self.assertEqual(1, len(list(folder.parent.glob("old-*/program"))))
            self.assertEqual(1, len(list(folder.parent.glob("old-*/requirements.txt"))))
            said = err.getvalue()
            self.assertEqual(folder, r.fetch(self.entry, "1.1", HERE))
            r.set_aside(folder)
            r.fetch(self.entry, "1.1", HERE)
            self.assertEqual({"alpha": "1.1", "alpha-run": "2.1"}, r.installed(spec, folder))
            self.assertNotIn("holds other", err.getvalue()[len(said):])
            self.assertIn("-c", asked[-1])      # the list of the first installation names every version
            self.assertNotIn("--uploaded-prior-to", asked[-1])
            # Somebody put another alpha-run beside the right alpha.
            python = r.script(folder, "python")
            start([python, "-m", "pip", "install", "--quiet", "--no-deps", "alpha-run==1.1"], check=True)
            self.assertEqual({"alpha": "1.1", "alpha-run": "1.1"}, r.installed(spec, folder))
            self.assertTrue(r.needed(self.entry, "1.1", HERE))
            r.fetch(self.entry, "1.1", HERE)
            self.assertEqual({"alpha": "1.1", "alpha-run": "2.1"}, r.installed(spec, folder))
            # Even with a good folder the list can belong to a different installation.
            saved = pin.read_bytes()
            pin.write_bytes(saved.replace(b"==2.1", b"==1.1"))
            self.assertTrue(r.needed(self.entry, "1.1", HERE))
            r.fetch(self.entry, "1.1", HERE)
            self.assertEqual(saved, pin.read_bytes())
            self.assertEqual(2, len(list(folder.parent.glob("old-*/requirements.txt"))))
            # A set that pip refuses leaves nothing but its log, and the sentence has both versions.
            wheel("alpha-run", "2.3", "Requires-Dist: alpha<1\n")
            with self.assertRaisesRegex(r.BadRelease, "alpha 1.2 and alpha-run 2.3 cannot be installed together"):
                r.fetch(self.entry, "1.2", HERE)
            self.assertEqual(folder, r.fetch(self.entry, None, HERE))
            self.assertEqual({"pip.log", "tries"}, {p.name for p in r.slot(self.entry, "1.2", HERE).iterdir()})

    def test_a_version_withdrawn_later(self):
        """Withdrawing the first file moves neither the day nor the cutoff."""
        spec = self.several()
        before = {v.name: (v.day, r.companions(spec, v.name, v.day)) for v in r.known(self.entry)}
        self.pages["alpha"]["1.2"] += [dict(self.pages["alpha"]["1.2"][0], upload_time_iso_8601="2025-01-25T09:00:00Z")]
        self.pages["alpha"]["1.2"][0]["yanked"] = self.pages["alpha-run"]["2.1"][0]["yanked"] = True
        self.assertEqual(before, {v.name: (v.day, r.companions(spec, v.name, v.day)) for v in r.known(self.entry)})

    def test_an_answer_from_before_the_hour(self):
        """One run reads the releases before midnight and settles the set after it."""
        spec = self.several()
        with r.one_run():
            self.assertEqual({"alpha-run": "2.1"}, r.companions(spec, "1.1", "2025-01-05"))
            self.pages["alpha-run"]["2.1.1"] = [dict(self.pages["alpha-run"]["2.1"][0], upload_time_iso_8601="2025-01-07T23:59:59.900000Z")]
            self.assertEqual({"alpha-run": "2.1.1"}, r.companions(spec, "1.1", "2025-01-05"))

            with patch.object(r, "urlopen", side_effect=OSError), self.assertRaisesRegex(ValueError, "Cannot read"):
                r.companions(spec, "1.1", "2025-01-05")

    def test_order(self):
        names = ["older", "v0.21.0", "2.1.0rc1", "b13642", "newer", "10"]
        self.write([dict(tag_name=n, published_at=f"2025-01-0{i+1}T12:00:00Z") for i, n in enumerate(names)])
        rows = r.known(self.entry)
        self.assertEqual([v.name for v in rows], ["b13642", "10", "2.1.0rc1", "v0.21.0", "newer", "older"])
        self.assertEqual([v.order for v in rows], [[13642], [10], [2, 1, 0], [0, 21, 0], None, None])
        self.assertTrue(rows[2].early)
        self.assertEqual(r.known(self.entry, 2), rows[:2])

    def test_a_name_before_its_files(self):
        """A publisher names a release first and adds its files later. Until those of this platform are there, the one before is the newest."""
        self.publish()
        rows = self.publish("v2")
        whole = next(row for row in rows if row["tag_name"] == "v2")
        half = dict(whole, tag_name="v3", assets=[dict(a, name=a["name"].replace("v2", "v3")) for a in whole["assets"] if HERE not in a["name"]])
        self.write([*rows, half, dict(tag_name="v4", assets=[])])
        for platform, has in ((HERE, [False, False, True, True]), (PHONE, [False, True, True, True]), (None, [True] * 4)):
            with self.subTest(platform):
                self.assertEqual(list(zip(["v4", "v3", "v2", "v1"], has)), [(x.name, x.there) for x in r.known(self.entry, None, platform)])
        self.assertEqual("tag-v2", self.fetch(None).parent.name)
        # The command that looks after the sources asks the newest name all the same: its files may have other names from now on.
        self.assertIn("v4 archive", str(r.check({"a": self.entry}, HERE)["a"]))
        # A build that takes more files is asked for only by who wants it.
        self.entry["programs"][HERE].update(build="cpu", builds=dict(cuda=dict(archive="cuda-{release}.zip")))
        self.assertEqual([True, False], [r.known(self.entry, None, HERE, builds)[2].there for builds in (["cpu"], ["cpu", "cuda"])])
        # Where no release has them, the newest says what it lacks.
        self.entry["programs"][HERE]["archive"] = "gone-{release}.zip"
        with self.assertRaisesRegex(ValueError, "v4 archive gone-v4.zip not there yet"):
            self.fetch(None)

    def test_early(self):
        self.publish()
        rows = self.publish("v2", "--prerelease")
        rows.extend([dict(tag_name="v3", draft=True)] +
                    [dict(tag_name="4-" + s) for s in ("Beta", "DEV", "nightly", "preview", "rc2")])
        self.write(rows)
        listed = r.known(self.entry)
        self.assertEqual([v.name for v in listed if not v.early], ["v1"])
        self.assertEqual(self.fetch(None), self.fetch("v1"))
        self.assertTrue(self.fetch("v2").is_dir())
        draft = dict(rows[0], draft=True, prerelease=False)
        self.write([draft, *rows])
        self.assertEqual(listed, r.known(self.entry))
        self.write([dict(tag_name="v2", draft=True)])
        with self.assertRaisesRegex(ValueError, "No final release"):
            self.fetch(None)

    def test_final_with_commit(self):
        self.publish("v1.0.0")
        tag = "v2.0.0+git.bd3c539"
        self.publish(tag)
        self.assertEqual(self.fetch(None), self.fetch(tag))
        self.assertTrue(r.describe("2.0rc1+git.bd3c539").early)

    def test_pypi_pre_releases(self):
        for kind in ("a", "b", "c", "rc", "alpha", "beta", "pre", "preview", "dev"):
            for suffix in (kind + "1", "." + kind, "-" + kind.upper() + "_2"):
                with self.subTest(suffix=suffix):
                    release = r.describe("1.0" + suffix)
                    self.assertTrue(release.early)
                    self.assertEqual([1, 0], release.order)
                    self.assertTrue(r.same("v" + release.name, release.name))
        for tag in ("b13793", "1.0.post1", "1.0-cpu", "1.0+build.2"):
            self.assertFalse(r.describe(tag).early, tag)

    def test_builds(self):
        for tag in ("b13793", "b13795", "b13797", "b13800-extra", "xb13801"):
            self.publish(tag, "--prerelease")
        self.publish("v1.2.0")
        self.fetch("v1.2.0")
        self.entry["releases"] = {"from": self.index.as_uri(), "names": "b[0-9]+"}
        builds = r.known(self.entry)
        self.assertEqual([b.name for b in builds], ["b13797", "b13795", "b13793"])
        self.assertTrue(all(b.early for b in builds))
        with self.assertRaisesRegex(ValueError, "No final release"):
            self.fetch(None)
        self.entry["releases"]["early"] = True
        self.assertEqual(self.fetch(None), self.fetch(builds[0]))
        self.assertIn("example-engine b13797", self.cli("check")[1])
        with self.assertRaisesRegex(ValueError, "No release named v1.2.0"):
            self.fetch("v1.2.0")

    def test_programs_of_one_release(self):
        """Each build has archives and a folder of its own. Libraries of a second archive stand beside the program."""
        def asset(name, **files):
            path = self.root / name
            with zipfile.ZipFile(path, "w") as pack:
                for inside, data in files.items():
                    pack.writestr(inside.replace("__", "/"), data)
            return dict(name=name, browser_download_url=path.as_uri(), digest="sha256:" + hashlib.sha256(path.read_bytes()).hexdigest())
        self.write([dict(tag_name="v1", published_at="2025-01-01T00:00:00Z",
                         assets=[asset("tool-v1.zip", tool="plain"), asset("tool-v1-fast.zip", bin__tool="fast"), asset("libraries.zip", top__driver="library"),
                                 asset("twice.zip", tool="another")])])
        fast = dict(archive=["tool-{release}-fast.zip", "libraries.zip"], program="bin/tool")
        self.entry.update(programs={HERE: dict(archive="tool-{release}.zip", program="tool", build="plain",
                                               builds=dict(fast=fast, twice=dict(archive=["tool-{release}.zip", "twice.zip"])))})
        del self.entry["version"]
        self.assertEqual(["tool-v1.zip"], r.archives_of(self.entry, "v1", HERE))
        self.assertEqual(["tool-v1-fast.zip", "libraries.zip"], r.archives_of(self.entry, "v1", HERE, "fast"))
        folders = {}
        for build in ("plain", "fast"):
            entry = engines.on(self.entry, HERE, build)
            folders[build] = r.fetch(entry, "v1", HERE)
            self.assertEqual(build, r.program_of(entry, folders[build], HERE).read_text(encoding="utf-8"))
        self.assertNotEqual(*folders.values())
        self.assertEqual("library", (folders["fast"] / "bin/driver").read_text(encoding="utf-8"))
        with self.assertRaisesRegex(ValueError, "twice.zip and tool-v1.zip both hold tool"):
            r.fetch(engines.on(self.entry, HERE, "twice"), "v1", HERE)
        status, out, err = self.cli("list", "example-engine")
        self.assertIn(f"fetched {HERE}+plain {HERE}+fast", out)
        self.assertIn("tool-v1.zip, tool-v1-fast.zip, libraries.zip, tool-v1.zip, twice.zip", self.cli("check")[1])
        self.assertIn("fast", self.cli("fetch", "example-engine", "v1", "--build", "fast")[1])

    def test_one_release_in_two_spellings(self):
        """1 and v1 are one release. It is kept once, under the name that its publisher gave it."""
        self.publish()
        folder = self.fetch("v1")
        self.assertEqual("v1", r.named(self.entry, "1").name)
        self.assertIsNone(r.named(self.entry, "3.7"))
        self.entry["releases"] = dict(r.source(self.entry), names=r"v[0-9.]+")
        self.assertEqual(folder, self.fetch("1"))
        with self.assertRaisesRegex(ValueError, "No release named nightly"):
            self.fetch("nightly")
        # Where the entry does not say how a name looks, the publisher's page tells it.
        self.entry["releases"] = self.index.as_uri()
        self.assertTrue((self.fetch("1") / "engine.py").is_file())
        # It stands on the first page in the other spelling, so nobody asks for a tag of this one.
        with patch.object(r, "urlopen", side_effect=[response([dict(tag_name="v1")])]) as get:
            self.assertEqual("v1", r.named({"releases": "github:ORG/example-engine"}, "1").name)
        self.assertEqual(1, get.call_count)

    def test_by_tag(self):
        page = self.publish()
        asset = next(a for a in page[0]["assets"] if HERE in a["name"])
        data = (self.root / asset["name"]).read_bytes()
        asset["browser_download_url"] = "https://example.org/file"
        self.entry["programs"][HERE]["archive"] = asset["name"]
        self.entry["releases"] = {"from": "github:ORG/example-engine", "names": "build/.*"}
        page[0]["tag_name"] = "build/1+2"
        replies = [response([dict(tag_name="build/3")]), response(page[0]), response(data)]
        with patch.object(r, "urlopen", side_effect=replies) as get:
            with self.assertRaisesRegex(ValueError, "No release named v1"):
                self.fetch()
            get.assert_not_called()
            self.assertTrue((self.fetch("build/1+2") / "engine.py").is_file())
        base = "https://api.github.com/repos/ORG/example-engine/releases"
        self.assertEqual([c.args[0].full_url for c in get.call_args_list],
                         [base + "?per_page=100", base + "/tags/build%2F1%2B2", "https://example.org/file"])

    def test_release_inside_a_tag(self):
        whole = self.publish("v2")[0]
        parts = {tag: [a for a in whole["assets"] if platform in a["name"]]
                 for tag, platform in (("phone-example-v2", PHONE), ("computer-example-v2", HERE), ("other-v3", HERE))}
        self.write([dict(whole, tag_name=tag, assets=assets) for tag, assets in parts.items()])
        self.entry["releases"] = {"from": self.index.as_uri(), "names": "(?:phone|computer)-example-(v[0-9]+)"}
        self.assertEqual([x.name for x in r.known(self.entry)], ["v2"])
        for platform in (HERE, PHONE):
            self.assertTrue((self.fetch("v2", platform) / "engine.py").is_file())
        with self.assertRaisesRegex(ValueError, "No release named v3"):
            self.fetch("v3")

    def test_draft_with_the_same_release(self):
        public = dict(self.publish()[0], tag_name="computer-v1-13")
        draft = dict(public, tag_name="computer-v1-12", draft=True, published_at=None)
        self.entry["releases"] = {"from": self.index.as_uri(), "names": r"computer-(v\d+)-\d+", "early": True}
        for rows in ([draft, public], [public, draft], [draft]):
            with self.subTest(first=rows[0]["tag_name"], count=len(rows)):
                self.write(rows)
                self.assertEqual([("v1", True, False)] if public in rows else [],
                                 [(x.name, x.there, x.early) for x in r.known(self.entry, platform=HERE)])

    def test_release_inside_a_tag_on_a_later_page(self):
        self.entry["releases"] = {"from": "github:ORG/example-engine", "names": "example-(v[0-9]+)"}
        pages = [[dict(tag_name=f"other-{n}") for n in range(100)], [dict(tag_name="example-v1")]]
        with patch.object(r, "urlopen", side_effect=[response(p) for p in pages]) as get:
            with self.assertRaisesRegex(ValueError, "not there yet"):
                self.fetch()
        base = "https://api.github.com/repos/ORG/example-engine/releases?per_page=100"
        self.assertEqual([c.args[0].full_url for c in get.call_args_list], [base, base + "&page=2"])

    def test_no_word_for_the_version(self):
        self.publish()
        del self.entry["version"]
        folder = self.fetch()
        self.assertEqual(r.program_of(self.entry, folder, HERE), folder / "engine.py")
        del self.entry["releases"]
        self.assertEqual(r.known(self.entry), [])

    def test_pattern(self):
        rows = self.publish("b21")
        spec = self.entry["programs"][HERE]
        spec["archive"] = "*{release}*"
        names = [a["name"] for a in rows[0]["assets"]]
        with self.assertRaisesRegex(ValueError, "more than one archive") as error:
            self.fetch("b21")
        for name in names:
            self.assertIn(name, str(error.exception))
        spec["archive"] = "example-*-b{version}-" + HERE + ".*"
        self.assertTrue(self.fetch("b21").is_dir())

    def test_missing(self):
        self.publish("v1", "--missing", HERE)
        for _ in range(3):
            with self.assertRaisesRegex(ValueError, "not there yet.*android-arm64"):
                self.fetch()
        self.publish()
        self.assertTrue(self.fetch().is_dir())
        self.assertTrue(self.fetch(platform=PHONE).is_dir())

    def test_late_upload(self):
        rows = self.publish()
        for asset in rows[0]["assets"]:
            asset["state"] = "starter"
        self.write(rows)
        with self.assertRaisesRegex(ValueError, "not there yet"):
            self.fetch()
        self.publish()
        self.assertTrue(self.fetch().is_dir())

    def test_download_outage(self):
        self.publish()
        request = r.request
        def offline(url, target=None, part=None):
            if target:
                raise ValueError("Cannot read archive. Check the network")
            return request(url)
        with patch.object(r, "request", offline):
            for _ in range(4):
                with self.assertRaisesRegex(ValueError, "Check the network"):
                    self.fetch()
        self.assertTrue(self.fetch().is_dir())

    def test_again(self):
        self.publish("v1", "--wrong-digest")
        retry = "fetch example-engine v1 --again"
        for i in range(3):
            code, _, err = self.cli("fetch", "example-engine", "v1")
            self.assertEqual(code, 1)
            self.assertIn("runtimes.jsonl:7: example-engine Wrong SHA-256", err)
            self.assertEqual(retry in err, i == 2)
        self.publish()
        with patch.object(r, "request") as get, self.assertRaisesRegex(ValueError, "Stopped after three.*" + retry):
            self.fetch()
        get.assert_not_called()
        self.assertTrue(self.fetch(platform=PHONE).is_dir())
        self.assertEqual(self.cli("fetch", "example-engine", "v1", "--again")[0], 0)
        self.assertTrue(self.fetch().is_dir())
        # The way out names the build that failed.
        self.entry["programs"][HERE].update(build="plain", builds={"fast": {}})
        fast = engines.on(self.entry, HERE, "fast")
        home = r.slot(fast, "v1", HERE)
        home.mkdir(parents=True)
        (home / "tries").write_bytes(b"...")
        with self.assertRaisesRegex(ValueError, retry + " --build fast$"):
            r.fetch(fast, "v1", HERE)

    def test_one_retry_a_week(self):
        self.publish("v1", "--wrong-digest")
        for _ in range(3):
            with self.assertRaisesRegex(r.BadRelease, "Wrong SHA-256"):
                self.fetch()
        home = r.slot(self.entry, "v1", HERE)
        tries, told = home / "tries", home / "told"
        cause = dict(new="v2", old="v1")
        last = tries.stat().st_mtime
        now = last + 7 * 86400
        with patch.object(r, "time", return_value=now - 1):
            self.assertIn(home, r.spent(self.entry, HERE))
            told.touch()
            with self.assertRaisesRegex(r.BadRelease, "Stopped"):
                self.fetch()
            self.assertEqual(last, tries.stat().st_mtime)
        with patch.object(r, "time", return_value=now):
            self.assertIsNone(r.stopped(self.entry, cause, HERE))
            self.assertFalse(r.spent(self.entry, HERE))
            with self.assertRaisesRegex(r.BadRelease, "Wrong SHA-256.*--again"):
                self.fetch()
            self.assertEqual(b"...", tries.read_bytes())
            self.assertAlmostEqual(tries.stat().st_mtime, now, delta=1)
            self.assertIn("seven days", r.stopped(self.entry, cause, HERE))
            with self.assertRaisesRegex(r.BadRelease, "Stopped"):
                self.fetch()

    def test_missing_program(self):
        self.publish()
        self.entry["programs"][HERE]["program"] = "missing"
        for _ in range(3):
            with self.assertRaisesRegex(ValueError, "lacks missing"):
                self.fetch()
        with self.assertRaisesRegex(ValueError, "fetch example-engine v1 --again"):
            self.fetch()
        self.assertFalse(list(self.cache.rglob("engine.py")))

    def test_digest(self):
        self.publish("v1", "--wrong-digest")
        with self.assertRaisesRegex(ValueError, "Wrong SHA-256"):
            self.fetch()
        self.assertFalse(list(self.cache.rglob("engine.py")))

    def test_pin(self):
        def unsigned(speed):
            rows = self.publish("v1", "--faster", str(speed))
            for asset in rows[0]["assets"]:
                asset.pop("digest")
            self.write(rows)
        unsigned(1)
        with contextlib.redirect_stderr(io.StringIO()) as notes:
            folder = self.fetch()
            shutil.rmtree(folder)
            unsigned(2)
            with self.assertRaisesRegex(ValueError, "changed since the first fetch"):
                self.fetch()
        self.assertIn("no SHA-256", notes.getvalue())

    def pack(self, kind, name, link=False):
        path = self.root / ("example-engine-v1-" + HERE + "." + kind)
        data = b"../outside" if link else b"test"
        if kind == "zip":
            with zipfile.ZipFile(path, "w") as z:
                info = zipfile.ZipInfo(name)
                info.external_attr = ((stat.S_IFLNK if link else stat.S_IFREG) | 0o755) << 16
                z.writestr(info, data)
        else:
            with tarfile.open(path, "w:gz") as t:
                info = tarfile.TarInfo(name)
                info.size, info.mode = len(data), 0o755
                if link:
                    info.type, info.linkname = tarfile.SYMTYPE, "../outside"
                t.addfile(info, io.BytesIO(data))
        digest = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
        self.write([dict(tag_name="v1", assets=[dict(name=path.name, browser_download_url=path.as_uri(),
                                                       digest=digest)])])
        return path

    def test_unsafe(self):
        outside = self.root / "outside"
        for kind in ("zip", "tar.gz"):
            for name in ("../escape", outside.as_posix(), "C:/escape", r"..\escape", "link"):
                with self.subTest(kind=kind, name=name), self.assertRaisesRegex(ValueError, "Unsafe archive"):
                    r.unpack(self.pack(kind, name, name == "link"), self.root / "files")
                self.assertFalse(outside.exists())
                self.assertFalse((self.root / "escape").exists())

    def test_mark(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            tool = folder / "tool"
            tool.write_bytes(b"a")

            def mark(own=False):
                r.digest.cache_clear()
                return r.mark(tool, folder, own)

            alone = mark()
            self.assertEqual(alone, mark(True))
            (folder / "notes.txt").write_text("x")
            self.assertEqual(alone, mark())
            (folder / "libexample.so.1").write_bytes(b"b")
            self.assertNotEqual(alone, mark())
            self.assertEqual(mark(), mark(True))
            r.digest.cache_clear()
            before, times = r.mark(tool, folder, True), tool.stat()
            tool.write_bytes(b"c")
            os.utime(tool, ns=(times.st_atime_ns, times.st_mtime_ns))       # a copy that keeps the times of the file it came from
            if os.name != "nt": self.assertNotEqual(before, r.mark(tool, folder, True))
            tool.write_bytes(b"a")
            record = folder / "lib/example-1.dist-info/RECORD"
            record.parent.mkdir(parents=True)
            record.write_text("../bin/tool,sha256=1,2\nexample.py,sha256=3,4\n")
            package = mark()
            record.write_text("example.py,sha256=3,4\n../bin/tool,sha256=9,2\n")
            self.assertEqual(package, mark())
            record.write_text("example.py,sha256=5,4\n")
            self.assertNotEqual(package, mark())
            # The libraries of a package are read too, so that its first launch finds them where that of any other program does.
            with patch.object(Path, "read_bytes", autospec=True, side_effect=Path.read_bytes) as read:
                mark()
            self.assertIn("libexample.so.1", [call.args[0].name for call in read.call_args_list])

    def test_real_listings(self):
        for listing, library in [("ubuntu-x64", "libggml.so"), ("macos-arm64", "libggml.dylib")]:
            table = Path(__file__).with_name("fixtures") / f"llama-{listing}.lst"
            zipped = listing.startswith("macos")
            path = self.root / listing
            links = {}
            with zipfile.ZipFile(path, "w") if zipped else tarfile.open(path, "w:gz") as archive:
                for line in table.read_text(encoding="utf-8").splitlines():
                    mode, _, _, _, rest = line.split(maxsplit=4)
                    name, _, link = rest.partition(" -> ")
                    bits = int("".join("0" if c == "-" else "1" for c in mode[1:]), 2)
                    data = b""
                    if link:
                        links[Path(name).name] = link
                    elif name.endswith("/llama-cli"):
                        data = ("import pathlib, runpy\n"
                                f"runpy.run_path(str(pathlib.Path(__file__).with_name('{library}')))").encode()
                    elif "libggml" in name and "1.3.0" in name:
                        data = b"print('example-engine b13793')"
                    if zipped:
                        info = zipfile.ZipInfo(name)
                        info.create_system = 3
                        kind = {"d": stat.S_IFDIR, "l": stat.S_IFLNK, "-": stat.S_IFREG}[mode[0]]
                        info.external_attr = (kind | bits) << 16
                        archive.writestr(info, link.encode() or data)
                    else:
                        info = tarfile.TarInfo(name)
                        info.type = {"d": tarfile.DIRTYPE, "l": tarfile.SYMTYPE, "-": tarfile.REGTYPE}[mode[0]]
                        info.mode, info.size, info.linkname = bits, len(data), link
                        archive.addfile(info, io.BytesIO(data))
            folder = self.root / (listing + "-files")
            r.unpack(path, folder)
            root = folder / "llama-b13793"
            self.assertEqual(len(list(root.iterdir())), 61)
            self.assertEqual((root / library).read_bytes(), (root / links[links[library]]).read_bytes())
            if os.name != "nt":
                for name, target in links.items():
                    self.assertEqual(os.readlink(root / name), target)
                self.assertTrue(os.access(root / "llama-cli", os.X_OK))
                self.assertFalse(os.access(root / "LICENSE", os.X_OK))
            out = subprocess.check_output([sys.executable, root / "llama-cli"], encoding="utf-8")
            self.assertEqual(out.strip(), "example-engine b13793")

    def link_archive(self, links):
        path = self.root / "links.tar.gz"
        with tarfile.open(path, "w:gz") as archive:
            for name, target, kind in links:
                info = tarfile.TarInfo(name)
                info.type, info.linkname = kind, target
                archive.addfile(info)
            info = tarfile.TarInfo("lib/data")
            info.size = 4
            archive.addfile(info, io.BytesIO(b"test"))
        return path

    def test_hard_links(self):
        path = self.link_archive([("bin/tool", "../lib/first", tarfile.SYMTYPE),
                                  ("lib/first", "lib/second", tarfile.LNKTYPE),
                                  ("lib/second", "lib/data", tarfile.LNKTYPE)])
        folder = self.root / "files"
        r.unpack(path, folder)
        self.assertTrue((folder / "lib/first").samefile(folder / "lib/data"))
        self.assertEqual((folder / "bin/tool").read_bytes(), b"test")
        with patch.object(os, "link", side_effect=PermissionError), patch.object(Path, "symlink_to", side_effect=PermissionError):
            copy = self.root / "copy"
            r.unpack(path, copy)
            self.assertFalse((copy / "bin/tool").is_symlink())
            self.assertEqual((copy / "bin/tool").read_bytes(), b"test")

    def test_bad_links(self):
        (self.root / "outside").write_bytes(b"outside")
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
            for i, target in enumerate(("../outside", "/lib/data", "missing", "a", "C:/lib/data")):
                with self.subTest(kind=kind, target=target), self.assertRaisesRegex(ValueError, "Unsafe archive"):
                    path = self.link_archive([("a", "b", kind), ("b", target, kind)])
                    r.unpack(path, self.root / f"files-{kind.decode()}-{i}")
        self.assertEqual((self.root / "outside").read_bytes(), b"outside")

    def test_link_leaves_and_returns(self):
        path = self.link_archive([("a", "../files/lib/data", tarfile.SYMTYPE)])
        with self.assertRaisesRegex(ValueError, "Unsafe archive link"):
            r.unpack(path, self.root / "files")

    def test_broken_archive(self):
        self.pack("zip", "link", link=True)
        for _ in range(3):
            with self.assertRaisesRegex(ValueError, "cannot be unpacked.*Unsafe archive"):
                self.fetch()
        with self.assertRaisesRegex(ValueError, "fetch example-engine v1 --again"):
            self.fetch()

    def test_wrapper_and_mode(self):
        for kind in ("tar.gz", "zip"):
            with self.subTest(kind=kind):
                self.pack(kind, "wrapper/bin/engine.py")
                self.entry["programs"][HERE]["program"] = "bin/engine.py"
                path = self.fetch() / "bin/engine.py"
                self.assertEqual(path.read_bytes(), b"test")
                if os.name != "nt":
                    self.assertEqual(path.stat().st_mode & 0o111, 0o111)
                shutil.rmtree(self.cache)

    def test_interrupted(self):
        self.publish()
        unpack = r.unpack

        def cut(path, folder):
            unpack(path, folder)
            raise KeyboardInterrupt

        with patch.object(r, "unpack", cut), self.assertRaises(KeyboardInterrupt):
            self.fetch()
        self.assertFalse(list(self.cache.rglob("engine.py")))
        self.assertTrue(self.fetch().is_dir())

    def test_full_disk_at_install_mark(self):
        self.publish()
        folder = r.slot(self.entry, "v1", HERE) / "program"
        opened = Path.open
        def full(path, mode="r", *args, **kw):
            if path.name == ".installing" and "x" in mode:
                raise OSError(errno.ENOSPC, "Disk full")
            return opened(path, mode, *args, **kw)
        with patch.object(Path, "open", full), self.assertRaisesRegex(OSError, "Disk full"):
            self.fetch()
        self.assertFalse(folder.exists())
        self.assertEqual(folder, self.fetch())
        self.assertTrue(r.marked(folder, ".ready"))
        plain = self.root / "plain"
        plain.mkdir()
        self.assertEqual(plain.stat().st_mode, folder.stat().st_mode)
        self.assertFalse([p for p in folder.parent.iterdir() if p.is_dir() and p != folder])

    def test_a_weekly_retry_that_fails_in_another_way(self):
        """No network, a full disk or the end of the night: it takes its turn again a week later, and the night speaks of it."""
        home = r.slot(self.entry, "v1", HERE)
        home.mkdir(parents=True)
        tries, told, now = home / "tries", home / "told", time.time()
        for error in (ValueError("No matching distribution"), OSError("no network"), KeyboardInterrupt(), r.BadRelease("Wrong SHA-256")):
            tries.write_bytes(b"...")
            os.utime(tries, (1, 1))
            told.touch()
            with self.subTest(error=error), patch.object(r, "time", return_value=now):
                with self.assertRaises(type(error)), r.attempt(self.entry, home, "v1"): raise error
                self.assertEqual(b"...", tries.read_bytes())
                self.assertAlmostEqual(tries.stat().st_mtime, now, delta=1)
                self.assertIn(home, r.spent(self.entry, HERE))
                with self.assertRaisesRegex(r.BadRelease, "Stopped"), r.attempt(self.entry, home, "v1"): self.fail("tried again")
        # What a person wrote there stays, whatever happens.
        os.utime(tries, (1, 1))
        told.write_text("mine")
        with self.assertRaises(ValueError), r.attempt(self.entry, home, "v1"): raise ValueError("no network")
        self.assertEqual("mine", told.read_text())
        os.utime(tries, (1, 1))
        with self.assertRaisesRegex(ValueError, "told is not an empty notice"), r.attempt(self.entry, home, "v1", again=True): self.fail("tried")
        self.assertEqual(("mine", b"..."), (told.read_text(), tries.read_bytes()))
        told.unlink()
        tries.write_bytes(b"note")
        for again in (False, True):
            with self.assertRaisesRegex(ValueError, "not a retry count"), r.attempt(self.entry, home, "v1", again=again): self.fail("tried")
        self.assertEqual(b"note", tries.read_bytes())

    def test_occupied_folder_is_left_alone(self):
        folder = self.root / "program"
        folder.mkdir()
        before = folder.stat().st_ino
        new = self.root / "new"
        new.mkdir()
        for put in (lambda: r.reserve(folder), lambda: r.move_into(new, folder)):
            with self.assertRaisesRegex(ValueError, "occupied"): put()
            self.assertEqual(before, folder.stat().st_ino)
            self.assertEqual([], list(folder.iterdir()))
        self.assertTrue(new.is_dir())

    def test_stop_at_ready_mark(self):
        self.publish()
        folder = r.slot(self.entry, "v1", HERE) / "program"
        def stop_after(move):
            def move_then_stop(src, dest):
                result = move(src, dest)
                if Path(dest) == folder / ".ready": raise KeyboardInterrupt
                return result
            return move_then_stop
        with patch.object(os, "link", stop_after(os.link)), patch.object(Path, "rename", stop_after(Path.rename)), \
                self.assertRaises(KeyboardInterrupt):
            self.fetch()
        self.assertFalse((folder / ".installing").exists())
        self.assertTrue(r.marked(folder, ".ready"))
        self.assertEqual(folder, r.fetch(self.entry, "v1", HERE, again=True))

    def test_together(self):
        self.publish()
        with patch.object(r, "unpack", wraps=r.unpack) as unpack, ThreadPoolExecutor(1) as pool:
            pending = pool.submit(self.fetch)
            one = self.fetch()
            two = pending.result()
        self.assertEqual(one, two)
        self.assertTrue((one / "engine.py").is_file())
        unpack.assert_called_once()

    def test_version(self):
        self.publish()
        self.entry["programs"][HERE]["environment"] = {"LIB": "{folder}/lib"}
        with patch.dict(os.environ, GH_TOKEN="private"), \
                patch.object(r.subprocess, "check_output", wraps=subprocess.check_output) as run:
            folder = self.fetch(r.known(self.entry)[0])
            self.assertEqual(r.program_of(self.entry, folder, HERE), folder / "engine.py")
        run.assert_called_once()
        env = run.call_args.kwargs["env"]
        self.assertEqual(env["LIB"], f"{folder}/lib")
        self.assertNotIn("GH_TOKEN", env)

    def test_version_is_asked_once(self):
        """A program that is started before each launch has its files in memory. One that has no words for its version has not."""
        self.publish()
        with patch.object(r.subprocess, "check_output", wraps=subprocess.check_output) as run:
            for _ in range(3):
                folder = self.fetch()
                self.assertEqual(r.program_of(self.entry, folder, HERE), folder / "engine.py")
            run.assert_called_once()
            shutil.rmtree(folder)       # another copy is asked again
            r.program_of(self.entry, self.fetch(), HERE)
        self.assertEqual(2, run.call_count)

    def test_a_copy_that_broke_after_its_first_start(self):
        """A program that is gone is fetched again. One that is there and no longer starts is asked again with --again."""
        self.publish()
        program = r.program_of(self.entry, self.fetch(), HERE)
        program.rename(program.with_name("mine"))       # somebody tries a program of their own there
        with self.assertRaisesRegex(ValueError, "Cannot start"), contextlib.redirect_stderr(io.StringIO()) as err:
            r.program_of(self.entry, self.fetch(), HERE)
        program = r.program_of(self.entry, self.fetch(), HERE)
        kept, = self.cache.rglob("mine")
        self.assertEqual("program", kept.parent.name)
        self.assertIn(f"{kept.parent} does not work. Delete it by hand if nothing in it is yours", err.getvalue())
        self.assertTrue(program.is_file())
        program.write_text("import sys; sys.exit(1)", encoding="utf-8")     # as when a library beside it is gone
        with self.assertRaisesRegex(ValueError, "Cannot start"):
            r.program_of(self.entry, r.fetch(self.entry, "v1", HERE, again=True), HERE)
        self.assertEqual(program, r.program_of(self.entry, self.fetch(), HERE))

    def test_no_version(self):
        self.publish()
        folder = self.fetch()
        self.entry["version"]["read"] = r"build (\d+)"
        with self.assertRaisesRegex(ValueError, "No version.*Check version.read"):
            r.program_of(self.entry, folder, HERE)
        self.assertFalse(folder.exists())

    def test_version_receipt_in_archive(self):
        path = self.root / f"example-engine-v2-{HERE}.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("wrapper/engine.py", "print('example-engine v1')")
            archive.writestr("wrapper/.said", "v2")
        asset = dict(name=path.name, browser_download_url=path.as_uri(), digest=r.file_hash(path).hexdigest())
        self.write([dict(tag_name="v2", assets=[asset])])
        with self.assertRaisesRegex(r.BadRelease, r"\.said"):
            r.program_of(self.entry, self.fetch("v2"), HERE)
        self.assertFalse((r.slot(self.entry, "v2", HERE) / "program").exists())

    def test_wrong(self):
        rows = self.publish("v2")
        rows[0]["tag_name"] = "v1"
        self.write(rows)
        self.entry["programs"][HERE]["archive"] = "example-engine-v2-" + HERE + ".*"
        for _ in range(3):
            folder = self.fetch()
            with self.assertRaisesRegex(ValueError, "says v2, expected v1"):
                r.program_of(self.entry, folder, HERE)
            self.assertFalse(folder.exists())
            self.assertNotIn("fetched", self.cli("list", "example-engine")[1])

        with self.assertRaisesRegex(ValueError, "fetch example-engine v1 --again"):
            self.fetch()
        self.publish()
        self.entry["programs"][HERE]["archive"] = "example-engine-v1-" + HERE + ".*"
        self.assertEqual(self.cli("fetch", "example-engine", "v1", "--again")[0], 0)

    def test_start_failure(self):
        self.publish()
        with patch.object(r.subprocess, "check_output", side_effect=PermissionError):
            for _ in range(3):
                folder = self.fetch()
                with self.assertRaisesRegex(ValueError, "Cannot start"):
                    r.program_of(self.entry, folder, HERE)
                self.assertFalse(folder.exists())
        with self.assertRaisesRegex(ValueError, "fetch example-engine v1 --again"):
            self.fetch()
        tries, told = folder.parent / "tries", folder.parent / "told"
        told.touch()
        os.utime(tries, (1, 1))
        with patch.object(r.subprocess, "check_output", side_effect=PermissionError):
            with self.assertRaisesRegex(r.BadRelease, "Cannot start.*Stopped"):
                r.program_of(self.entry, self.fetch(), HERE)
        self.assertEqual(b"...", tries.read_bytes())
        with self.assertRaisesRegex(r.BadRelease, "Stopped"):
            self.fetch()
        os.utime(tries, (1, 1))
        r.program_of(self.entry, self.fetch(), HERE)
        self.assertEqual(b"", tries.read_bytes())
        self.assertFalse(told.exists())

    def test_phone(self):
        self.publish()
        folder = self.fetch(platform=PHONE)
        with patch.object(r.subprocess, "check_output") as run, contextlib.redirect_stderr(io.StringIO()) as notes:
            self.assertEqual(r.program_of(self.entry, folder, PHONE), folder / "engine.py")
        run.assert_not_called()
        self.assertIn("Check the version on android-arm64", notes.getvalue())

    def test_mac(self):
        self.publish()
        self.entry["programs"]["mac-arm64"] = self.entry["programs"][HERE]
        folder = self.fetch(platform="mac-arm64")
        with patch.object(r, "platform_here", return_value="mac-arm64"), \
                patch.object(r.subprocess, "check_output", side_effect=PermissionError), \
                self.assertRaisesRegex(ValueError, "Cannot start.*Privacy & Security"):
            r.program_of(self.entry, folder, "mac-arm64")

    def test_local(self):
        path = BUILDER.with_name("engine.py").absolute()
        del self.entry["releases"]
        self.entry["programs"][HERE] = dict(program=str(path))
        with patch.object(r, "request") as get:
            self.assertEqual(r.known(self.entry)[0].name, "0.1")
            self.assertEqual(self.fetch(None), path.parent)
            self.assertEqual(r.program_of(self.entry, path.parent, HERE), path)
        get.assert_not_called()
        self.assertFalse(self.cache.exists())

    def test_network(self):
        self.publish()
        folder = self.fetch()
        self.entry["releases"] = "github:ORG/example-engine"
        with patch.dict(os.environ, GITHUB_TOKEN="private"), patch.object(r, "urlopen", side_effect=OSError("private")) as get:
            with self.assertRaisesRegex(ValueError, "three tries.*network") as error:
                r.known(self.entry)
            self.assertNotIn("private", str(error.exception))
            self.assertEqual(self.fetch(), folder)
        self.assertEqual(get.call_count, 3)
        for call in get.call_args_list:
            self.assertGreater(call.kwargs["timeout"], 0)

    def test_no_more_answers(self):
        self.entry["releases"] = "github:ORG/example-engine"
        again = time.time() + 1800
        full = HTTPError("https://api.github.com/", 403, "rate limit exceeded",
                         {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(int(again))}, io.BytesIO())
        closed = HTTPError("https://api.github.com/", 403, "Forbidden", {"X-RateLimit-Remaining": "41"}, io.BytesIO())
        until = time.strftime("%H:%M", time.localtime(int(again)))
        for error, words, asked in [(full, f"no more answers until {until}.*GITHUB_TOKEN", 1), (closed, "three tries", 3)]:
            with self.subTest(words=words), patch.object(r, "urlopen", side_effect=error) as get, \
                    self.assertRaisesRegex(ValueError, words):
                r.known(self.entry)
            self.assertEqual(asked, get.call_count)

    def test_last_answer_stands_in_for_a_week(self):
        self.entry["releases"] = "github:ORG/example-engine"
        with patch.object(r, "urlopen", return_value=response([dict(tag_name="v7")])):
            r.known(self.entry)
        kept, = (self.cache / "answers").iterdir()
        for days, stands in [(6, True), (8, False)]:
            os.utime(kept, (time.time() - days * 86400,) * 2)
            err = io.StringIO()
            with self.subTest(days=days), patch.object(r, "urlopen", side_effect=OSError), contextlib.redirect_stderr(err):
                if stands:
                    self.assertEqual("v7", r.known(self.entry)[0].name)
                    self.assertRegex(err.getvalue(), r"three tries.*Its answer of \d{4}-\d\d-\d\d \d\d:\d\d is used")
                else:
                    self.assertRaisesRegex(ValueError, "three tries", r.known, self.entry)

    def test_bad_cached_tag(self):
        self.entry["releases"] = "github:ORG/example-engine"
        with patch.object(r, "urlopen", side_effect=[response([]), response(dict(tag_name="v1"))]):
            r.catalog(self.entry, "v1")
        path, = (p for p in (self.cache / "answers").iterdir() if "v1" in p.read_text())
        with patch.object(r, "urlopen", side_effect=OSError), contextlib.redirect_stderr(io.StringIO()):
            for text in ('{"assets":[]}', '{}', '[]', '[' * 10000 + ']' * 10000):
                path.write_text(text)
                with self.subTest(size=len(text)), self.assertRaisesRegex(r.BadAnswer, re.escape(str(path))):
                    r.catalog(self.entry, "v1")

    def test_answer_that_cannot_be_kept(self):
        self.entry["releases"] = "github:ORG/example-engine"
        self.cache.write_text("a file where the folder should be", encoding="utf-8")
        with patch.object(r, "urlopen", return_value=response([dict(tag_name="v7")])) as get:
            self.assertEqual("v7", r.known(self.entry)[0].name)
        self.assertEqual(1, get.call_count)

    def test_names_that_windows_keeps(self):
        both = [patch.object(r.os.path, "isreserved", create=True, side_effect=lambda name: name == "NUL"),
                patch.object(r, "Path", side_effect=lambda name: SimpleNamespace(is_reserved=lambda: name == "NUL"))]
        for ask in both[:1] if hasattr(os.path, "isreserved") else both:
            with ask, patch.object(r.os, "name", "nt"):
                self.assertEqual([True, False, False], [r.safe(n) for n in ("bin/tool.exe", "bin/NUL", "bin/tool. ")])

    def test_short_read(self):
        short = response(b"cut")
        short.headers["Content-Length"] = "4"
        target = self.root / "download"
        # What arrives counts against the limit of the run, and a limit that is reached is no fault of the network to try again.
        limit = r.fetch_file.Allowance(5e-9, {})
        token = r.fetch_file.allowance.set(limit)
        try:
            with patch.object(r, "urlopen", side_effect=lambda *a, **k: response(b"sixty-six")) as get, \
                    self.assertRaisesRegex(ValueError, r"engine\.zip expected unknown bytes, received 5 bytes before --download ran out"):
                r.request("https://example.org/engine.zip", self.root / "limited", Path("engine.zip"))
            self.assertEqual((1, 0), (get.call_count, limit.left))
        finally:
            r.fetch_file.allowance.reset(token)
        with patch.object(r, "urlopen", side_effect=[TimeoutError, short, response(b"done")]):
            digest = r.request("https://example.org/file", target)
        self.assertEqual(target.read_bytes(), b"done")
        self.assertEqual(digest, hashlib.sha256(b"done").hexdigest())

    def test_platform(self):
        for system, cpu, name in [("Darwin", "arm64", "mac-arm64"), ("Linux", "x86_64", "linux-x64"),
                                  ("Windows", "AMD64", "windows-x64"), ("Linux", "aarch64", "linux-arm64")]:
            with patch.object(r.platform, "system", return_value=system), patch.object(r.platform, "machine", return_value=cpu):
                self.assertEqual(r.platform_here(), name)

    def test_python(self):
        self.entry["programs"][HERE] = dict(python="example-engine", program="example")
        self.entry["version"]["run"] = ["{program}", "--version"]
        self.write([dict(tag_name="v1")])
        scripts = Path("Scripts" if os.name == "nt" else "bin")
        python = scripts / ("python.exe" if os.name == "nt" else "python")
        script = scripts / ("example.exe" if os.name == "nt" else "example")

        lines = [f"line {n}" for n in range(40)]
        def install(args, check=False, stdout=None, stderr=None):
            if args[1:3] == ["-m", "venv"]:
                self.assertTrue(check)
                self.assertEqual(args[0], sys.executable)
                (args[-1] / scripts).mkdir(parents=True)
                (args[-1] / python).touch(mode=0o755)
            else:
                folder = args[0].parent.parent
                self.assertEqual(args[:4], [folder / python, "-m", "pip", "install"])
                self.assertIn("example-engine==1", args)
                self.assertEqual(stderr, subprocess.STDOUT)
                print(*lines, file=stdout, sep="\n")
                (folder / script).touch()
                self.assertTrue(check)
                if code:
                    raise subprocess.CalledProcessError(code, args)

        code = 1
        with patch.object(subprocess, "run", side_effect=install), contextlib.redirect_stderr(io.StringIO()) as err:
            for _ in range(4):
                with self.assertRaisesRegex(ValueError, "Cannot install example-engine==1.*pip.log"):
                    self.fetch()
            self.assertEqual(err.getvalue().splitlines(), lines[-10:] * 4)
            self.assertFalse(list(self.cache.rglob("program")))
            log = r.slot(self.entry, "v1", HERE) / "pip.log"
            self.assertEqual(log.read_text(encoding="utf-8").splitlines(), lines)
        code = 0
        with patch.object(subprocess, "run", side_effect=install) as run, contextlib.redirect_stderr(io.StringIO()) as err:
            folder = self.fetch()
            self.assertEqual(self.fetch(), folder)
            self.assertEqual(len(err.getvalue().splitlines()), 1)
            self.assertIn(str(log), err.getvalue())
            self.assertEqual(log.read_text(encoding="utf-8").splitlines(), lines)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args_list[0].args[0][-1], folder)
        with patch.object(subprocess, "check_output", return_value="example-engine 1"):
            self.assertEqual(r.program_of(self.entry, folder, HERE), folder / script)

    def test_python_that_a_package_takes(self):
        """A package can ask for a newer Python than the one that runs this program."""
        self.entry["programs"][HERE] = dict(python="example-engine", program="example")
        self.write([dict(tag_name="v1")])
        old = "ERROR: Ignored the following versions that require a different python version: 1 Requires-Python >=3.11; 2 Requires-Python >=3.12\n"
        none = ("ERROR: Could not find a version that satisfies the requirement example-engine==1 (from versions: 0.9)\n"
                "ERROR: No matching distribution found for example-engine==1\n")
        plain, network = r"Cannot install example-engine==1\. See .*pip\.log", r"example-engine==1\. Check the network\. See .*pip\.log"
        other = "ERROR: Package 'example-engine' requires a different Python: 3.9.25 not in '>=3.11'\n"
        slow = "WARNING: Retrying (Retry(total=1)) after connection broken\n" + none
        for says, installed, tried, error in [
                ({"this": old + none, "other": ""}, "other", ["this", "other"], None),
                ({"this": other, "other": ""}, "other", ["this", "other"], None),
                ({"this": other, "other": none}, None, ["this", "other"], plain),
                ({"this": None, "other": ""}, "other", ["this", "other"], None),        # a Python without venv
                ({"this": none, "other": old, "third": ""}, "third", ["this", "other", "third"], None),
                ({"this": none, "other": slow}, None, ["this", "other"], network),
                ({"this": none, "other": old + none}, None, ["this", "other"], plain),
                ({"this": slow, "other": ""}, None, ["this"], network),
                ({"this": "a library is missing\n", "other": ""}, None, ["this"], plain)]:
            shutil.rmtree(self.cache, ignore_errors=True)
            began = []
            def run(args, check, stdout, stderr):
                if args[1:3] == ["-m", "venv"]:
                    began.append(args[0])
                    if says[args[0]] is None:
                        print("ensurepip is not available", file=stdout)
                        raise subprocess.CalledProcessError(1, args)
                    python = r.script(args[-1], "python")
                    python.parent.mkdir(parents=True, exist_ok=True)
                    python.touch(mode=0o755)
                elif said := says[began[-1]]:
                    print(said, end="", file=stdout)
                    raise subprocess.CalledProcessError(1, args)
                else: r.script(args[0].parent.parent, "example").touch()
            with self.subTest(says=says), patch.object(r, "pythons", return_value=[[name] for name in says]), \
                    patch.object(subprocess, "run", side_effect=run), contextlib.redirect_stderr(io.StringIO()) as err:
                if error:
                    with self.assertRaisesRegex(ValueError, error): self.fetch()
                    self.assertEqual(says[tried[-1]], err.getvalue())
                    log = (r.slot(self.entry, "v1", HERE) / "pip.log").read_text(encoding="utf-8")
                    self.assertEqual("".join([says["this"], *(f"\n{name}:\n{says[name]}" for name in tried[1:])]), log)
                else:
                    self.fetch()
                    self.assertIn(f"example-engine==1 installed with {installed}. See ", err.getvalue())
                self.assertEqual(tried, began)
                self.assertEqual([], list(r.slot(self.entry, "v1", HERE).glob("old-*")))        # what this call made it takes away itself

    def test_pythons_of_this_computer(self):
        there = {"python3.12": "/opt/python3.12", "python3.14": "/opt/python3.14"}
        me = f"python3.{sys.version_info.minor}"
        with patch.object(r.shutil, "which", side_effect=there.get):
            self.assertEqual([[sys.executable], *([there[k]] for k in there if k != me)], list(r.pythons()))
        with patch.object(r.shutil, "which", side_effect=dict(there, py="C:/py.exe").get), patch.object(r.os, "name", "nt"):
            found = list(r.pythons())
        self.assertEqual([sys.executable], found[0])
        self.assertIn(["C:/py.exe", "-3.13"] if sys.version_info.minor != 13 else ["/opt/python3.12"], found)

    def cli(self, *args):
        # The reader itself, on a folder of its own.
        entry = dict(self.entry, label="Example engine", kinds=["gguf"], run=["{program}"], reads=dict(reply="stdout"))
        lists = self.root / "lists"
        lists.mkdir(exist_ok=True)
        rows = [entry, dict(id="other", label="Other", kinds=["onnx"], runner="matrix")]
        (lists / "runtimes.jsonl").write_text("#\n" * 6 + "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        out, err, read = io.StringIO(), io.StringIO(), read_lists.read
        with patch.object(read_lists, "read", lambda: read(lists)), \
                patch.object(sys, "argv", ["releases.py", *args]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            return r.main(), out.getvalue(), err.getvalue()

    def test_a_list_that_cannot_be_read(self):
        def read():
            raise read_lists.BrokenList("bounds.jsonl:1: no JSON object. Mend the line.")
        with patch.object(read_lists, "read", read), patch.object(sys, "argv", ["releases.py", "list", "one"]), \
                contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as end:
            r.main()
        self.assertEqual((2, True), (end.exception.code, "bounds.jsonl:1: no JSON object" in err.getvalue()))

    def test_terminal_heading(self):
        self.publish()
        with patch.object(io, "StringIO", type("Terminal", (io.StringIO,), {"isatty": lambda self: True})):
            status, out, err = self.cli("check")
        self.assertEqual(0, status, err)
        self.assertEqual("Engine  Release  Platform  Program", out.splitlines()[0])
        self.assertNotIn("Engine  Release", self.cli("check")[1])

    def test_week_guide(self):
        import test_week
        text = Path(__file__).with_name("README.md").read_text(encoding="utf-8")
        section = re.search(r"^## [^\n]*new release.*?(?=^## )", text, re.M | re.S | re.I)
        self.assertIsNotNone(section)
        self.assertLessEqual(len(section[0].splitlines()), 22)
        lines = [shlex.split(line) for block in re.findall(r"^```sh\n(.*?)^```", section[0], re.M | re.S)
                 for line in block.splitlines()]
        cmd, clock = lines
        self.assertEqual(cmd + ["--clock", "Fri 05:30"], clock)
        self.assertEqual(["python3", "next/week.py"], cmd[:2])
        book = read_lists.read(Path(__file__).with_name("lists"))
        names = ["llama.cpp", "litert-lm"]
        self.assertTrue(all(book.files_for(name, "qwen3-0.6b") for name in names))
        garden = test_week.Garden()
        self.addCleanup(garden.doCleanups)
        with patch.object(test_week, "LISTS", test_week.LISTS.replace('"fruit"', '"qwen3-0.6b"').replace('"core"', '"cpu"')):
            garden.setUp()
        garden.rules.update(names=names)
        garden.go(*cmd[2:])
        self.assertEqual(2, len(garden.seats()))
        self.assertIn("--model qwen3-0.6b", " ".join(garden.trace()))
        garden.go(*cmd[2:], tags=["v2", "v1"])
        self.assertEqual(2, sum(o["cause"]["old"] == "v1" for o in garden.orders()))
        done = subprocess.run([sys.executable, "-B", *clock[1:]], cwd=garden.home, text=True, capture_output=True, check=True)
        for word in ("30 5 * * 5", "StartCalendarInterval", "Register-ScheduledTask"):
            self.assertIn(word, done.stdout)

    def test_check_workers(self):
        with patch.object(r, "Thread") as thread:
            r.check(dict.fromkeys(range(9), self.entry), HERE)
        self.assertEqual(thread.call_count, 4)
        self.assertEqual([call[0] for call in thread.return_value.method_calls], ["start"] * 4 + ["join"] * 4)
        for call in thread.call_args_list:
            self.assertTrue(call.kwargs["daemon"])

    def test_check_timeout(self):
        started, release = threading.Event(), threading.Event()
        threads = []
        start = None

        def slow(entry):
            threads.append(threading.current_thread())
            started.set()
            release.wait(30)
            return {}

        caller = threading.current_thread()
        clock = iter([0, 54.95])

        def now():
            nonlocal start
            if threading.current_thread() is not caller:
                return 0
            value = next(clock)
            if value:
                self.assertTrue(started.wait(30), "the resolver did not start")
                # Only the wait for the busy resolver has a one-second bound.
                start = time.monotonic()
            return value

        try:
            with patch.object(r, "catalog", slow), patch.object(r, "monotonic", now):
                status, out, err = self.cli("check")
            self.assertIsNotNone(start)
            self.assertLess(r.monotonic() - start, 1)
            self.assertEqual(len(threads), 1)
            self.assertTrue(threads[0].is_alive())
            self.assertEqual(status, 1)
            self.assertIn("other is measured by ./bench matrix. It cannot be measured here.", out)
            self.assertIn("runtimes.jsonl:7: example-engine Source timed out", err)
        finally:
            release.set()
            for worker in threads:
                worker.join()

    def test_cli(self):
        self.publish()
        self.publish("v2", "--prerelease")
        self.assertIn("example-engine-v1-" + HERE, self.cli("check")[1])
        self.assertIn("engine.py", self.cli("fetch", "example-engine")[1])
        self.assertIn("android-arm64", self.cli("fetch", "example-engine", "v2", "--platform", PHONE)[2])
        status, out, err = self.cli("list", "example-engine")
        self.assertEqual((status, err), (0, ""))
        self.assertIn("early fetched android-arm64", out)
        self.assertIn("fetched " + HERE, out)
        self.publish("v3", "--missing", HERE)
        status, out, err = self.cli("check")
        self.assertEqual(status, 1)
        self.assertIn("other is measured by ./bench matrix. It cannot be measured here.", out)
        self.assertRegex(err, r"runtimes.jsonl:7.*not there yet.*python3 next/releases.py list example-engine")
        self.assertEqual((0, ""), self.cli("check", "--platform", PHONE)[::2])
        # A phone's program can come from elsewhere, and its releases can have other names.
        self.entry["programs"][PHONE]["releases"] = dict(**{"from": self.index.as_uri()}, names="v[12]")
        self.assertIn("v3", self.cli("list", "example-engine")[1])
        self.assertNotIn("v3", self.cli("list", "example-engine", "--platform", PHONE)[1])
        self.assertIn(PHONE + " example-engine-v1-", self.cli("check", "--platform", PHONE)[1])

    def test_package_for_another_machine(self):
        self.entry["programs"][PHONE] = dict(python="example-engine", program="example-engine")
        with patch.object(subprocess, "run") as run:
            status, _, err = self.cli("fetch", "example-engine", "v1", "--platform", PHONE)
        self.assertEqual((1, []), (status, run.call_args_list))
        self.assertIn("installed on the machine that runs it. Run this command on " + PHONE, err)

    def test_own_program_of_another_platform(self):
        entry = dict(version=self.entry["version"], programs={PHONE: dict(program="/data/local/tmp/tool")})
        self.assertEqual([], r.known(entry))

    def test_private_program(self):
        self.write([])
        folder = r.slot(self.entry, "v1", HERE) / "program"
        folder.mkdir(parents=True)
        memo = folder / "memo"
        memo.write_bytes(b"mine")
        with self.assertRaisesRegex(ValueError, "program.*Move"):
            self.fetch()
        self.assertEqual(memo.read_bytes(), b"mine")

    def test_private_environment(self):
        self.entry["programs"][HERE] = dict(python="example-engine", program="example")
        self.write([dict(tag_name="v1")])
        folder = r.slot(self.entry, "v1", HERE) / "program"
        folder.mkdir(parents=True)
        with patch.object(subprocess, "run") as run, self.assertRaisesRegex(ValueError, "program.*Move"):
            self.fetch()
        run.assert_not_called()
        self.assertTrue(folder.is_dir())

    def test_install_mark(self):
        self.entry["programs"][HERE] = dict(python="example-engine", program="example")
        self.write([dict(tag_name="v1")])
        def stop(args, **kw):
            self.assertNotIn("--clear", args)
            self.assertEqual([x.name for x in args[-1].iterdir()], [".installing"])
            raise KeyboardInterrupt
        with patch.object(subprocess, "run", stop), self.assertRaises(KeyboardInterrupt):
            self.fetch()

    def test_linked_release(self):
        self.write([])
        home = r.slot(self.entry, "v1", HERE)
        home.parent.mkdir(parents=True)
        private = self.root / "private"
        (private / "program").mkdir(parents=True)
        home.symlink_to(private, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "tag-v1.*link.*away"):
            self.fetch()
        self.assertEqual(list(private.iterdir()), [private / "program"])

    def test_linked_root(self):
        disk = self.root / "disk"
        disk.mkdir()
        self.cache.symlink_to(disk, target_is_directory=True)
        self.publish()
        self.assertTrue(self.fetch().is_relative_to(disk))

    def test_answer_links(self):
        path = self.cache / "answers" / "answer.json"
        path.parent.mkdir(parents=True)
        self.index.write_bytes(b"[]")
        path.with_suffix("." + str(os.getpid())).symlink_to(self.index)
        r.keep(path, [1])
        self.assertEqual(self.index.read_bytes(), b"[]")
        for link in (os.link, os.symlink):
            path.unlink()
            link(self.index, path)
            r.keep(path, [2])
            self.assertTrue(path.samefile(self.index))
            self.assertEqual(self.index.read_bytes(), b"[]")

    def test_failed_lookup_after_interruption(self):
        folder = r.slot(self.entry, "v1", HERE) / "program"
        folder.mkdir(parents=True)
        (folder / ".installing").write_bytes(str(folder.stat().st_ino).encode())
        (folder / "mine").write_bytes(b"mine")
        self.write([dict(tag_name="v1", assets=[])])
        with self.assertRaisesRegex(ValueError, "archive.*not there yet"):
            self.fetch()
        self.assertTrue((folder / ".installing").is_file())
        self.publish()
        self.assertEqual(self.fetch(), folder)
        self.assertTrue((folder / "engine.py").is_file())
        self.assertEqual([b"mine"], [path.read_bytes() for path in self.cache.rglob("mine")])

    def test_what_a_killed_installation_left_cannot_be_moved(self):
        """A file in it is in use for a moment. It is not an installation that this call began, so nothing of it is deleted."""
        self.publish()
        folder = r.slot(self.entry, "v1", HERE) / "program"
        folder.mkdir(parents=True)
        (folder / ".installing").write_bytes(str(folder.stat().st_ino).encode())
        (folder / "mine").write_bytes(b"mine")
        with patch.object(r, "set_aside", wraps=r.set_aside, side_effect=[PermissionError(13, "in use", str(folder)), DEFAULT]):
            with self.assertRaisesRegex(OSError, "in use"):
                self.fetch()
        self.assertEqual([b"mine"], [path.read_bytes() for path in self.cache.rglob("mine")])
        self.assertEqual(folder, self.fetch())
        self.assertEqual([b"mine"], [path.read_bytes() for path in self.cache.rglob("mine")])

    def test_linked_tries(self):
        self.publish()
        home = r.slot(self.entry, "v1", HERE)
        home.mkdir(parents=True)
        os.link(self.index, home / "tries")
        before = self.index.read_bytes()
        with self.assertRaisesRegex(ValueError, "tries.*link.*away"):
            r.fetch(self.entry, "v1", HERE, again=True)
        self.assertEqual(self.index.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
