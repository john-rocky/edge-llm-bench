#!/usr/bin/env bash
# One build for a version search (scripts/engine_bisect.py): LiteRT-LM's litert_lm_advanced_main for android_arm64 at any
# commit, optionally with another commit of one library it pulls in, or with one commit taken out again.
#
#   build_litert_lm_step.sh --work DIR --ndk DIR --label NAME --ref SHA
#       [--use NAME=SHA]   build with this commit of XNNPACK, KleidiAI or litert instead of the one the tree names
#       [--drop NAME=SHA]  take this one commit out again (NAME: litert_lm, XNNPACK or litert), the rest unchanged
#       [--gpu none|static] none (default): no GPU accelerator is linked in, for CPU rows; static: as the tree builds
#       [--jobs N]
#       [--check yes]      only put the sources together and ask bazel which commit of each library it takes: a cheap
#                          way to see whether a commit comes out cleanly. Nothing is compiled, nothing is kept.
#
# Every build of one search runs here with the same NDK, flags and output base, so two builds differ in what the
# command line names and in nothing else. It writes DIR/builds/NAME/: the tool, the tree's Android .so files,
# SHA256SUMS and BUILD_INFO, whose lib_* lines say which commit of each library was really compiled: for a library
# replaced here the folder bazel read, for the others bazel's own answer (query //external:NAME). The .so files and the
# pins registry of the bench are not touched. Exit 0 = built (or already built), 1 = the build failed, 2 = usage,
# 3 = a commit to take out does not come out cleanly.
# Needs: bazelisk, git, git-lfs, python3, curl, tar, an Android NDK for this host.
set -euo pipefail

WORK="" NDK="" LABEL="" REF="" GPU=none JOBS="" CHECK="" USES=() DROPS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --work) WORK="$2" ;; --ndk) NDK="$2" ;; --label) LABEL="$2" ;; --ref) REF="$2" ;; --gpu) GPU="$2" ;;
    --jobs) JOBS="$2" ;; --check) CHECK="$2" ;; --use) USES+=("$2") ;; --drop) DROPS+=("$2") ;;
    *) echo "ERROR: unknown argument $1" >&2; exit 2 ;;
  esac
  shift 2
done
SHA='^[0-9a-f]{40}$'
[[ -n "$WORK" && -d "$NDK" && "$LABEL" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ && "$REF" =~ $SHA ]] || {
  echo "ERROR: --work, --ndk (an NDK folder), --label and --ref (40 hex digits) are needed" >&2; exit 2; }
[[ "$GPU" == none || "$GPU" == static ]] || { echo "ERROR: --gpu none or static" >&2; exit 2; }
for pair in ${USES[@]+"${USES[@]}"} ${DROPS[@]+"${DROPS[@]}"}; do
  [[ "${pair%%=*}" =~ ^(XNNPACK|KleidiAI|litert|litert_lm)$ && "${pair#*=}" =~ $SHA ]] || {
    echo "ERROR: $pair: NAME=<40 hex digits>, NAME one of XNNPACK, KleidiAI, litert, litert_lm" >&2; exit 2; }
done
[[ " ${DROPS[*]-}" != *" KleidiAI="* ]] || { echo "ERROR: --drop takes litert_lm, XNNPACK or litert" >&2; exit 2; }

mkdir -p "$WORK/builds" "$WORK/libs"
WORK="$(cd "$WORK" && pwd)"
OUT="$WORK/builds/$LABEL"
WANT="ref=$REF use=${USES[*]-} drop=${DROPS[*]-} gpu=$GPU ndk=$(sed -n 's/^Pkg.Revision *= *//p' "$NDK/source.properties")"
if [[ -f "$OUT/BUILD_INFO" ]]; then
  if grep -qxF "want=$WANT" "$OUT/BUILD_INFO" && (cd "$OUT" && sha256sum --quiet -c SHA256SUMS); then
    echo "== already built: $OUT"; exit 0
  fi
  echo "ERROR: $OUT holds another build ($(grep '^want=' "$OUT/BUILD_INFO"))" >&2; exit 2
fi

export GIT_LFS_SKIP_SMUDGE=1 GIT_TERMINAL_PROMPT=0 ANDROID_NDK_HOME="$NDK"
url_of() {
  case "$1" in
    litert_lm) echo https://github.com/google-ai-edge/LiteRT-LM.git ;;
    litert) echo https://github.com/google-ai-edge/LiteRT.git ;;
    XNNPACK) echo https://github.com/google/XNNPACK.git ;;
  esac
}
# tree NAME SHA FOLDER: that commit's files in FOLDER, clean
tree() {
  local store="$WORK/libs/$1.git" url
  url="$(url_of "$1")"
  [[ -d "$store" ]] || { git init -q --bare "$store"; git -C "$store" remote add origin "$url"; }
  git -C "$store" cat-file -e "$2^{commit}" 2>/dev/null || git -C "$store" fetch -q --depth 2 origin "$2"
  if [[ ! -e "$3/.git" ]]; then
    git -C "$store" worktree prune
    git -C "$store" worktree add -q --detach -f "$3" "$2"
  fi
  # what follows throws away every change in FOLDER: only in a folder this script made
  (cd "$3" && [[ "$(git rev-parse --git-common-dir)" -ef "$store" ]]) || {
    echo "ERROR: $3 is a clone of its own, not made here: move it away or name another --work (--build-work of ./bench bisect)" >&2; exit 2; }
  git -C "$3" checkout -q --force --detach "$2"
  git -C "$3" clean -q -f -d -e /bazel-\*
}
# take_out NAME SHA FOLDER: that one commit reversed on top of what FOLDER holds
take_out() {
  local store="$WORK/libs/$1.git"
  # --depth 2 brings the commit and its first parent: the change is read between the two
  git -C "$store" rev-parse -q --verify "$2^1^{commit}" >/dev/null 2>&1 || git -C "$store" fetch -q --depth 2 origin "$2"
  git -C "$store" diff --binary "$2^1" "$2" > "$WORK/drop.patch"
  git -C "$3" apply -R --3way "$WORK/drop.patch" 2>"$WORK/drop.err" || {
    echo "ERROR: $1 $2 does not come out cleanly:" >&2; cat "$WORK/drop.err" >&2; exit 3; }
  ! git -C "$3" diff --name-only --diff-filter=U | grep -q . || { echo "ERROR: $1 $2 comes out with conflicts" >&2; exit 3; }
  echo "== taken out: $1 $2 ($(git -C "$3" diff --stat HEAD | tail -1))"
}

SRC="$WORK/src"
echo "== LiteRT-LM $REF"
tree litert_lm "$REF" "$SRC"
git -C "$SRC" lfs pull --include 'prebuilt/android_arm64/*'
for d in ${DROPS[@]+"${DROPS[@]}"}; do [[ "${d%%=*}" != litert_lm ]] || take_out litert_lm "${d#*=}" "$SRC"; done

NOTES=()
OVERRIDES=()
for u in ${USES[@]+"${USES[@]}"}; do
  name="${u%%=*}" sha="${u#*=}" dir="$WORK/libs/$LABEL-${u%%=*}"
  if [[ "$name" == KleidiAI ]]; then
    rm -rf "${dir:?}"; mkdir -p "$dir"
    curl -fsSL "https://gitlab.arm.com/kleidi/kleidiai/-/archive/$sha/kleidiai-$sha.tar.gz" | tar -xz -C "$dir" --strip-components=1 ||
      { echo "ERROR: KleidiAI $sha: its archive did not come" >&2; exit 1; }
  else
    tree "$name" "$sha" "$dir"
    for d in ${DROPS[@]+"${DROPS[@]}"}; do [[ "${d%%=*}" != "$name" ]] || take_out "$name" "${d#*=}" "$dir"; done
    # the patches LiteRT-LM's own WORKSPACE puts on this library, where they still fit; said when they do not
    while IFS= read -r p; do
      [[ -n "$p" ]] || continue
      if git -C "$dir" apply --check "$SRC/$p" 2>/dev/null; then git -C "$dir" apply "$SRC/$p"; NOTES+=("$name: with $p")
      else NOTES+=("$name: $p does not fit this commit, left out"); fi
    done < <(python3 - "$SRC/WORKSPACE" "$name" <<'PY'
import re, sys
text = open(sys.argv[1], encoding="utf-8").read()
m = re.search(r'http_archive\(\s*name = "%s",(.*?)\n\)' % re.escape(sys.argv[2]), text, re.S)
patches = re.search(r"patches = \[(.*?)\]", m.group(1), re.S) if m else None
for label in re.findall(r'"@?/?/?([^"]+)"', patches.group(1)) if patches else ():
    print(label.lstrip("@/").replace(":", "/"))
PY
)
  fi
  # bazel takes a folder as a repository only with one of these files at its top
  [[ -e "$dir/MODULE.bazel" || -e "$dir/WORKSPACE" || -e "$dir/WORKSPACE.bazel" || -e "$dir/REPO.bazel" ]] || touch "$dir/REPO.bazel"
  OVERRIDES+=("--override_repository=$name=$dir")
done
for d in ${DROPS[@]+"${DROPS[@]}"}; do
  [[ "${d%%=*}" == litert_lm || " ${USES[*]-} " == *" ${d%%=*}="* ]] || {
    echo "ERROR: --drop $d needs --use ${d%%=*}=<the commit it is taken out of>" >&2; exit 2; }
done

if [[ "$GPU" == none ]]; then
  # as android/scripts/build_litert_lm_main.sh does for its -pregpu builds; a tree without the line links none anyway
  perl -0pi -e 's#("\@platforms//os:android": \[)\s*"\@litert//litert/runtime/accelerators/gpu:ml_drift_(?:gpu|cl_gl)_accelerator",\s*(\],)#$1$2#' \
    "$SRC/runtime/executor/BUILD"
fi

cd "$SRC"
BASE="$WORK/bazel"
BAZEL=(bazelisk "--output_base=$BASE")
ARGS=(--config=android_arm64 --enable_platform_specific_config --copt=-ULITERT_DISABLE_OPENCL_SUPPORT)
[[ -z "$JOBS" ]] || ARGS+=("--jobs=$JOBS")
lib_line() { # which commit of a library went into the build
  local name="$1" def dir
  for o in ${OVERRIDES[@]+"${OVERRIDES[@]}"}; do
    if [[ "$o" == "--override_repository=$name="* ]]; then
      dir="${o#--override_repository="$name"=}"
      [[ "$(readlink -f "$BASE/external/$name")" == "$(readlink -f "$dir")" ]] || { echo "ERROR: bazel did not read $dir for $name" >&2; return 1; }
      for u in "${USES[@]}"; do [[ "${u%%=*}" != "$name" ]] || echo "lib_$name=${u#*=} (replaced here)"; done
      return 0
    fi
  done
  def="$("${BAZEL[@]}" query "//external:$name" --output=build 2>/dev/null || true)"
  echo "lib_$name=$(printf '%s' "$def" | sed -n 's/.*strip_prefix = "[^"]*-\([0-9a-f]\{40\}\)".*/\1/p' | head -1)"
}

if [[ -n "$CHECK" ]]; then
  for u in ${USES[@]+"${USES[@]}"}; do "${BAZEL[@]}" query "${OVERRIDES[@]}" "@${u%%=*}//:all" > /dev/null 2> "$WORK/check.err" || { tail -5 "$WORK/check.err" >&2; exit 1; }; done
  for name in XNNPACK KleidiAI pthreadpool slinky cpuinfo litert org_tensorflow; do lib_line "$name"; done
  for n in ${NOTES[@]+"${NOTES[@]}"}; do echo "note=$n"; done
  git checkout -q --force HEAD
  echo "== checked: $LABEL goes together (nothing built)"; exit 0
fi
LOG="$WORK/builds/$LABEL.log"
T0=$(date +%s)
build() { "${BAZEL[@]}" build "${ARGS[@]}" ${OVERRIDES[@]+"${OVERRIDES[@]}"} //runtime/engine:litert_lm_advanced_main; }
echo "== bazel build $LABEL (log: $LOG)"
if ! build > "$LOG" 2>&1; then
  if grep -q 'undeclared inclusion' "$LOG"; then
    # generated files of a library an earlier build left in this output base are found first: once more from an empty one
    echo "== stale generated files from an earlier build: once more from an empty output base"
    "${BAZEL[@]}" shutdown || true
    BASE="$WORK/bazel-$LABEL"
    BAZEL=(bazelisk "--output_base=$BASE")
    build >> "$LOG" 2>&1 || { grep -E '^ERROR|error:' "$LOG" | tail -12 >&2; exit 1; }
  else
    grep -E '^ERROR|error:' "$LOG" | tail -12 >&2; exit 1
  fi
fi
SECONDS_BUILD=$(( $(date +%s) - T0 ))

mkdir -p "$OUT.part"
cp -f bazel-bin/runtime/engine/litert_lm_advanced_main "$OUT.part/"
chmod 755 "$OUT.part/litert_lm_advanced_main"
find prebuilt/android_arm64 -maxdepth 1 -name '*.so' -size +1k -exec cp -f {} "$OUT.part/" \;
(cd "$OUT.part" && sha256sum -- * > SHA256SUMS.new && mv SHA256SUMS.new SHA256SUMS)
{
  echo "want=$WANT"
  echo "label=$LABEL"
  echo "commit=$REF"
  echo "commit_date=$(git log -1 --format=%cI)"
  echo "subject=$(git log -1 --format=%s)"
  for d in ${DROPS[@]+"${DROPS[@]}"}; do echo "taken_out=${d%%=*} ${d#*=}"; done
  echo "ndk=$(sed -n 's/^Pkg.Revision *= *//p' "$NDK/source.properties")"
  echo "bazel=$(cat .bazelversion 2>/dev/null || true)"
  echo "host=$(uname -sm)"
  echo "gpu_accelerator=$GPU"
  for name in XNNPACK KleidiAI pthreadpool slinky cpuinfo litert org_tensorflow; do lib_line "$name"; done
  for n in ${NOTES[@]+"${NOTES[@]}"}; do echo "note=$n"; done
  echo "built=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "seconds=$SECONDS_BUILD"
} > "$OUT.part/BUILD_INFO"
git checkout -q --force HEAD
mv "$OUT.part" "$OUT"
echo "== done: $OUT ($SECONDS_BUILD s)"
cat "$OUT/BUILD_INFO"
