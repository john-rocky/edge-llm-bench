"""A stand-in for the bench's Windows PC on a Linux host with PowerShell 7, for scripts/windows_week_selftest.py.

The PC is a folder: bench/ and models/ as on the host, share/ (its busy marker and notes), scene/ (what the PC is like
right now, one small file each), ssh.log (a line per connection), registry/ (the graphics preferences), net/ (what curl finds). The scripts of windows/
run there for real, in PowerShell 7, with prelude.ps1 in front: processes, waits, marks, the mutex, job.log and job.done
are real. What only Windows has is not: the functions of run_job.ps1 named in REPLACED read scene/ instead of counters
and the registry, and every pause is cut to scene/sleep of its length.

scene/ files: cpu (percent), gpu-mib, npu ("31 name"), indexer (there: Windows' search indexer is at work), adb and
working (cores that another program uses), localhost (there: llama-server names itself so, as its releases from b13642 on do), network (there: adb.exe works, the network moves 50 MB between two reads), free-gib,
free-commit-gib, wsl-running, wsl-machine (its virtual machine is there, listed or not), wsl-percent, engine-seconds, sleep,
one-by-one/ (there: an engine ends only when it finds the file `go` in it, which it takes away; one file ends one engine),
down (there: no connection opens and the open ones end), cut (there: the next folder on its way to the PC stops after its
first file, once). A Linux that gives its file cache back (drops.log, a line each)
takes free-gib and free-commit-gib away.

  standin.py ssh|scp|taskkill <words>   what the folder's own bin files call
"""
import base64
import datetime
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent
REPLACED = {
    "Get-CpuBusyPercent": "function Get-CpuBusyPercent([double]$Seconds = 1) { return [double](Scene cpu 1) }",
    "Get-TopProcesses": "function Get-TopProcesses { if (Scene indexer) { return @(\"SearchIndexer 0.2\") }; "
        "$once = Scene others-once; if ($once) { Remove-Item -LiteralPath (Join-Path $env:STANDIN 'scene/others-once'); "
        "return @(\"Others $once\", \"powershell 3\") }; "
        "if (Scene others) { return @(\"Others $(Scene others)\", \"powershell 3\") }; return @(\"System 0.05\") }",
    "Get-IndexerSeconds": "function Get-IndexerSeconds { if (Scene indexer) { return [Environment]::TickCount64 / 1000.0 + 1 * ($script:n = 1 + $script:n) }; return 0.0 }",
    "Get-Moved": "function Get-Moved { $script:moves = 1 + $script:moves; "
                 "return @{ adb = $(if (Scene adb) { 1.0 * $script:moves } else { 0.0 }); net = @{ air = $(if (Scene network) { 5e7 * $script:moves } else { 0.0 }) } } }",
    # program-a uses as many cores as the scene says, from the moment it says so
    "Get-ProcessSeconds": "function Get-ProcessSeconds { return @{ 77 = @{ name = \"program-a\"; seconds = [Environment]::TickCount64 / 1000.0 * [double](Scene working 0) } } }",
    "Get-ProgramClass": "function Get-ProgramClass([int]$Id, [string]$Name) { return \"other\" }",
    # the last value read stands in free-gib.read, so that a test knows when a run has seen it
    "Get-FreeGiB": "function Get-FreeGiB { $free = [double](Scene free-gib 24); "
                   "[IO.File]::WriteAllText((Join-Path $env:STANDIN \"free-gib.read\"), [string]$free); return $free }",
    "Get-GpuMemoryMiB": "function Get-GpuMemoryMiB { return [int](Scene gpu-mib 0) }",
    "Get-GpuSample": "function Get-GpuSample { return $null }",
    "Get-GpuPreference": "function Get-GpuPreference([string]$Exe) { $f = Join-Path $env:STANDIN \"registry/$($Exe.Replace([char]47, [char]95))\"; "
                         "if (Test-Path $f) { return [IO.File]::ReadAllText($f) }; return $null }",
    "Set-GpuPreference": "function Set-GpuPreference([string]$Exe, [string]$Value) { "
                         "[IO.File]::WriteAllText((Join-Path $env:STANDIN \"registry/$($Exe.Replace([char]47, [char]95))\"), $Value) }",
    "Remove-GpuPreference": "function Remove-GpuPreference([string]$Exe) { "
                            "Remove-Item (Join-Path $env:STANDIN \"registry/$($Exe.Replace([char]47, [char]95))\") -ErrorAction SilentlyContinue; return $true }",
    "Read-CpuCounters": "function Read-CpuCounters { $script:CpuReadError = \"no counters here\"; return $null }",
    "Get-CpuSets": "function Get-CpuSets { return @() }",
    "Initialize-EngineQos": "function Initialize-EngineQos { }",
    "Set-EngineQos": "function Set-EngineQos($Engine) { return [ordered]@{ mode = $EngineQos; state = \"high\" } }",
}
ENGINE = """#!{shell}
# an engine of the stand-in PC: prints the saved console text of its kind of launch
key=$(basename "$(dirname "$0")"); model=
for w in "$@"; do case "$w" in --model_path=*) model=${{w#*=}};; esac; done
case " $* " in
  *" -p 0 "*) key=$key-decode;; *" -p 1024 "*) key=$key-prefill;; *--backend=cpu*) key=$key-cpu;; *--backend=npu*) key=$key-npu;;
  *substr=Intel*) key=$key-igpu; : > "${{model}}_1_mldrift_program_cache.bin";; *) key=$key-gpu; : > "${{model}}_1_mldrift_program_cache.bin";;
esac
cat "$STANDIN/consoles/${{key#*@}}.txt" 2>/dev/null || cat "$STANDIN/consoles/$key.txt"
s=$(cat "$STANDIN/scene/engine-seconds" 2>/dev/null || echo 0.2)
read -rt "$s" <> <(:)
while [ -e "$STANDIN/scene/one-by-one" ] && ! rm "$STANDIN/scene/one-by-one/go" 2>/dev/null; do read -rt 0.05 <> <(:); done
exit 0
"""
SERVER = """#!{shell}
# llama-server.exe of the stand-in PC: says where it listens, answers through Windows/System32/curl.exe, stays until it is ended
cat "$STANDIN/consoles/$(basename "$(dirname "$0")")-server.txt"
echo "main: server is listening on http://$([ -e "$STANDIN/scene/localhost" ] && echo localhost || echo 127.0.0.1):8080"
read -r <> <(:)
"""


def script(path, text):
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def build(root, pwsh):
    """The PC's folder under `root` (not there yet) -> the environment its commands run with; bin-near/ holds the ssh and scp of
    the machine that reaches it."""
    for name in ("bench/engines", "models", "share/active", "scene", "registry", "net", "tmp", "consoles", "bin", "bin-near", "Windows/System32"):
        (root / name).mkdir(parents=True)
    near = {"ssh": "ssh", "scp": "scp"}
    for name in near:
        script(root / "bin-near" / name, f"#!/bin/bash\nexec {sys.executable} {HERE}/standin.py {name} \"$@\"\n")
    script(root / "Windows" / "System32" / "taskkill.exe", f"#!/bin/bash\nexec {sys.executable} {HERE}/standin.py taskkill \"$@\"\n")
    # a llama-server launch's client: each request has to be there, its answer is the saved one
    script(root / "Windows" / "System32" / "curl.exe", """#!/bin/bash
while [ $# -gt 0 ]; do
  case "$1" in
    --data-binary) [ -s "$(echo "${2#@}" | tr '\\\\' /)" ] || { echo "no request $2" >&2; exit 26; }; shift;;
    -o) cat "$STANDIN/consoles/answer.txt" > "$2"; echo 0.900; shift;;
  esac
  shift
done
""")
    script(root / "bin" / "powershell.exe", f"""#!/bin/bash
while :; do case "$1" in -NoProfile|-NonInteractive) shift;; -ExecutionPolicy) shift 2;; *) break;; esac; done
exec {pwsh} -NoProfile -File {HERE}/prelude.ps1 "$@"
""")
    script(root / "bin" / "powercfg", "#!/bin/bash\necho a power plan\n")
    script(root / "bin" / "curl.exe", """#!/bin/bash
# no network here: the last word's file name in net/
printf '%s\\n' "$@" >> "$STANDIN/curl.log"
while [ $# -gt 1 ]; do [ "$1" = -o ] && to=$2; shift; done
cp "$STANDIN/net/$(basename "$1")" "$to" 2>/dev/null || exit 22
""")
    script(root / "bin" / "wsl.exe", """#!/bin/bash
[ -e "$STANDIN/scene/wsl-running" ] || exit 0
case "$1" in --list) echo linux; exit 0;; esac
word="${@: -1}"
case "$word" in
  *drop_caches*) [ "$3 $4" = "-u root" ] || exit 1; echo "$*" >> "$STANDIN/drops.log"; rm -f "$STANDIN/scene/free-gib" "$STANDIN/scene/free-commit-gib";;
  *"/proc/stat"*) echo "cpu  0 0 0 0 0 0 0 0 0 0"; p=$(cat "$STANDIN/scene/wsl-percent" 2>/dev/null || echo 1); echo "cpu  $p 0 0 $((100 - p)) 0 0 0 0 0 0";;
  *) exec sh -c "$word";;
esac
""")
    return {"STANDIN": str(root), "TMPDIR": str(root / "tmp"), "DOTNET_CLI_TELEMETRY_OPTOUT": "1", "POWERSHELL_TELEMETRY_OPTOUT": "1", "NO_COLOR": "1"}


def engine(folder, exe, extra=()):
    """One engine folder: its program (run by a shell of its own, so that a process belongs to the folder) and other files."""
    folder.mkdir(parents=True, exist_ok=True)
    shell = folder / "engine-shell"
    if not shell.exists():
        shutil.copy2("/bin/bash", shell)
    script(folder / exe, (SERVER if exe == "llama-server.exe" else ENGINE).format(shell=shell))
    for name in extra:
        (folder / name).write_text(f"{folder.name}/{name}", encoding="utf-8")


def replace_functions(path):
    text = path.read_text(encoding="utf-8")
    for name, body in REPLACED.items():
        text, n = re.subn(r"^function " + name + r"\b.*?^}\n(?!\"@)", lambda m: body + "\n", text, count=1, flags=re.S | re.M)
        if n != 1:
            sys.exit(f"standin: {path} has no function {name}")
    path.write_text(text, encoding="utf-8")


def connect(root):
    """One connection to the PC: a line in its log, or the message of a host that does not answer."""
    if (root / "scene" / "down").exists():
        print("ssh: connect to host pc port 22: Operation timed out", file=sys.stderr)
        sys.exit(255)
    with open(root / "ssh.log", "a", encoding="utf-8") as fh:
        fh.write(datetime.datetime.now().isoformat() + "\n")


def without_options(words):
    return [w for n, w in enumerate(words) if w != "-o" and (n == 0 or words[n - 1] != "-o")]


def ssh(root, words):
    words = without_options(words)
    command = " ".join(words[1:])
    connect(root)
    found = re.search(r"-EncodedCommand (\S+)", command)
    text = base64.b64decode(found[1]).decode("utf-16-le") if found else command
    with tempfile.NamedTemporaryFile("w", suffix=".ps1", delete=False, encoding="utf-8") as fh:
        fh.write(text)
    child = subprocess.Popen([str(root / "bin" / "powershell.exe"), "-Text", fh.name], stdin=subprocess.DEVNULL)
    while child.poll() is None:
        if (root / "scene" / "down").exists():
            child.kill()
            print("client_loop: send disconnect: Broken pipe", file=sys.stderr)
            return 255
        time.sleep(0.05)
    os.unlink(fh.name)
    return child.returncode


def scp(root, words):
    words = [w for w in without_options(words) if not w.startswith("-")]
    connect(root)
    sources, target = words[:-1], words[-1]
    up = re.match(r"[\w.-]+:", target)
    to = pathlib.Path(target[up.end():] if up else target)
    for source in sources:
        source = pathlib.Path(source[re.match(r"[\w.-]+:", source).end():] if not up else source)
        if not source.exists():
            print(f"scp: {source}: No such file or directory", file=sys.stderr)
            return 1
        into = to / source.name if to.is_dir() else to
        if up and source.is_dir() and (root / "scene" / "cut").exists():
            (root / "scene" / "cut").unlink()
            into.mkdir(parents=True)
            shutil.copy2(min(p for p in source.iterdir() if p.is_file()), into)
            print("scp: Connection closed", file=sys.stderr)
            return 255
        if source.is_dir():
            shutil.copytree(source, into, dirs_exist_ok=True)
        else:
            shutil.copy2(source, into)
        if up:
            for path in ([into] if into.is_file() else into.rglob("run_job.ps1")):
                if path.name == "run_job.ps1":
                    replace_functions(path)
    return 0


def taskkill(words):
    pid = int(words[words.index("/PID") + 1])
    children = {}
    for line in subprocess.run(["ps", "-eo", "pid=,ppid="], capture_output=True, text=True, check=True).stdout.splitlines():
        child, parent = map(int, line.split())
        children.setdefault(parent, []).append(child)
    tree = [pid]
    for p in tree:
        tree += children.get(p, [])
    for p in tree:
        try:
            os.kill(p, signal.SIGKILL)
        except ProcessLookupError:
            pass
    return 0


if __name__ == "__main__":
    ROOT = pathlib.Path(os.environ["STANDIN"])
    sys.exit(taskkill(sys.argv[2:]) if sys.argv[1] == "taskkill" else {"ssh": ssh, "scp": scp}[sys.argv[1]](ROOT, sys.argv[2:]))
