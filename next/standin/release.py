"""Build local example-engine release assets and a GitHub releases list."""
import argparse
from datetime import datetime, timezone
import gzip
import hashlib
import io
import json
import math
from pathlib import Path
import re
import sys
import tarfile
import zipfile

PLATFORMS = "mac-arm64,linux-x64,windows-x64,android-arm64"


class Options(argparse.ArgumentParser):
    def error(self, message):
        sys.exit(f"release.py:1: {message}. Try python release.py v1 releases")


def archive(path, engine):
    # Explicit member info keeps host permissions, paths and clocks out of the bytes.
    if path.suffix == ".zip":
        member = zipfile.ZipInfo("engine.py")
        member.create_system = 3
        member.external_attr = 0o100644 << 16
        with zipfile.ZipFile(path, "w") as z:
            z.writestr(member, engine, compress_type=zipfile.ZIP_DEFLATED)
    else:
        member = tarfile.TarInfo("engine.py")
        member.size = len(engine)
        with path.open("wb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz:
            with tarfile.open(fileobj=gz, mode="w") as tar:
                tar.addfile(member, io.BytesIO(engine))


def main():
    parser = Options(allow_abbrev=False)
    parser.add_argument("version")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--faster", type=float, default=0.0)
    parser.add_argument("--platforms", default=PLATFORMS)
    parser.add_argument("--missing", choices=PLATFORMS.split(","))
    parser.add_argument("--wrong-digest", action="store_true")
    parser.add_argument("--prerelease", action="store_true")
    a = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._+-]*", a.version):
        sys.exit("release.py:1: invalid version. Try v1.0")
    if not math.isfinite(a.faster) or a.faster <= -100:
        sys.exit("release.py:1: invalid speed change. Try --faster 5")
    platforms = dict.fromkeys(a.platforms.split(","))
    if set(platforms) - set(PLATFORMS.split(",")):
        sys.exit(f"release.py:1: unknown platform. Try --platforms {PLATFORMS}")
    source = Path(__file__).with_name("engine.py").read_text(encoding="utf-8")
    source = source.replace('VERSION = "0.1"', f"VERSION = {a.version!r}")
    engine = source.replace("FASTER = 0", f"FASTER = {a.faster!r}").encode("utf-8")
    a.folder.mkdir(parents=True, exist_ok=True)
    index = a.folder / "releases.json"
    old = json.loads(index.read_text(encoding="utf-8")) if index.exists() else []
    assets = []
    for platform in platforms:
        ext = "zip" if platform.startswith(("mac-", "windows-")) else "tar.gz"
        path = a.folder / f"example-engine-{a.version}-{platform}.{ext}"
        if platform == a.missing:
            path.unlink(missing_ok=True)
            continue
        archive(path, engine)
        digest = "0" * 64 if a.wrong_digest else hashlib.sha256(path.read_bytes()).hexdigest()
        assets.append(dict(name=path.name, size=path.stat().st_size, digest="sha256:" + digest,
                           browser_download_url=path.resolve().as_uri()))
    release = dict(tag_name=a.version, name=f"example-engine {a.version}", draft=False,
                   prerelease=a.prerelease, assets=assets,
                   published_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    releases = [release] + [r for r in old if r["tag_name"] != a.version]
    index.write_text(json.dumps(releases, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    try:
        main()
    except json.JSONDecodeError as error:
        sys.exit(f"releases.json:{error.lineno}: {error.msg}. Try a new release folder")
    except (OSError, ValueError, TypeError, KeyError) as error:
        sys.exit(f"release.py:1: {error}. Try python release.py v1 new-folder")
