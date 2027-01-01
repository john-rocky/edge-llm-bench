#!/usr/bin/env bash
# Package the macOS arm64 or Linux x86-64 runners, metadata, checksums and notices.
# Run from the bench checkout in a neutral build root.
# Use the default Unix Makefiles build so compiler depfiles are available.
set -euo pipefail
umask 022
export GIT_OPTIONAL_LOCKS=0
export LC_ALL=C

if [[ $# != 1 && $# != 4 ]]; then
  echo "usage: $0 <build root> [tag commit torch-pin]" >&2
  exit 2
fi
build=$(cd "$1" && pwd -P)
packer=$(cd "$(dirname "$0")" && pwd -P)/release_package.py
exec "$build/venv/bin/python" -I "$packer" mac "$build" "${@:2}"
