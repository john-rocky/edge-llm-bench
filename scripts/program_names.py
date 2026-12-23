#!/usr/bin/env python3
"""The program names a record may hold.

A record says how busy other programs were, not which programs a person runs. It keeps a program's name only when the
program belongs to the operating system or is one of the engines the bench starts; every other program is "another app",
each an item of its own. The amounts stay as measured. The exact names go to a local file beside the run, which
git ignores.

  ps -Ao pcpu,pid,comm -r | head -5 | python3 scripts/program_names.py ps --log <run folder>/other-programs.local.txt
"""
import argparse
import datetime
import json
import os
import re
import sys
from pathlib import Path

LOCAL_LOG = "other-programs.local.txt"      # .gitignore
OTHER = "another app"
_log = None


def _words(*lines):
    return {name.lower() for line in lines for name in line.split()}


# Names as `ps` (macOS, Linux) and Get-Process (Windows) give them. A program that a person installs or opens is not
# listed here, also when it comes with the system (a browser, a developer's tool).
SHELL = _words("bash zsh perl grep find du ps tail lsof ssh sshd rsync")      # the shell and its small tools
MACOS = _words(
    "kernel_task launchd WindowServer mds mds_stores mdsync mdbulkimport corespotlightd spotlightknowledged",
    "spotlightknowledged.updater backupd syspolicyd trustd logd fseventsd cloudd bird fileproviderd mediaanalysisd",
    "photoanalysisd photolibraryd PerfPowerServices PerfPowerServicesSignpostReader dasd sysmond runningboardd tccd",
    "airportd coreaudiod contactsd duetexpertd nsurlsessiond spindump softwareupdated mobileassetd",
    "assetsubscriptiond biomesyncd remotepairingd usbmuxd usernoted sandboxd loginwindow diskimagesiod helpd triald",
    "triald_system deleted distnoted cfprefsd opendirectoryd powerd thermalmonitord ANECompilerService",
    "ApplicationsStorageExtension StorageManagementService Storage CoreDeviceService XprotectService",
    "XProtectPluginService Finder Dock SystemUIServer NotificationCenter AirDrop") | {"activity monitor", "siri ai"}
WINDOWS = _words(
    "System Idle Registry svchost services lsass csrss smss wininit winlogon dwm explorer sihost taskhostw dllhost",
    "RuntimeBroker backgroundTaskHost ShellExperienceHost StartMenuExperienceHost SearchHost SearchApp SearchIndexer",
    "SearchProtocolHost SearchFilterHost fontdrvhost conhost ctfmon spoolsv audiodg WmiPrvSE WUDFHost LogonUI LockApp",
    "MsMpEng MpDefenderCoreService NisSrv SecurityHealthService smartscreen TiWorker TrustedInstaller MoUsoCoreWorker",
    "wuauclt usoclient sppsvc wermgr WerFault CompatTelRunner SoftLandingTask WorkloadsSessionHost vmmem vmmemWSL vmwp",
    "wslhost BioIso NVDisplay.Container OneDriveSetup",
    "powershell sshd-session") | {"memory compression"}      # the last line: the job itself and its way in
LINUX = _words("khugepaged dbus-daemon snapd unattended-upgr apt apt-get dpkg packagekitd multipathd irqbalance")
PREFIXES = ("com.apple.", "xprotectremediator", "mdworker", "stextractionservice", "kworker/", "ksoftirqd/", "rcu_",
            "jbd2/", "irq/", "migration/", "kswapd", "kcompactd", "systemd")
ENGINES = _words("yardstick llama-bench llama-cli llama-server llama-mtmd-cli llama_main litert_lm_main llm-benchmark",
                 "coreai-build ortgenai_run model_benchmark benchmark_model whisper-cli")
KNOWN = SHELL | MACOS | WINDOWS | LINUX | ENGINES


def known(name):
    """Whether a record may name this program. "(name)" is how ps shows one that is just ending."""
    name = name.strip()
    if name.startswith("(") and name.endswith(")"):
        name = name[1:-1]
    return name.lower() in KNOWN or name.lower().startswith(PREFIXES)


def mask(found):
    """[(name, amount)] -> the same list as a record may hold it; nothing is written."""
    return [(name if known(name) or name == OTHER else OTHER, amount) for name, amount in found]


def log_beside(folder):
    """The run's folder: hide() writes the exact names there from now on."""
    global _log
    _log = Path(folder) / LOCAL_LOG


def hide(found, log=None):
    """[(name, amount)] -> the same list as a record may hold it; the names taken out go to `log` (log_beside) with
    their amounts. A run does not stop for a log that cannot be written."""
    hidden = [i for i, (name, _) in enumerate(found) if not (known(name) or name == OTHER)]
    out = mask(found)
    log = log or _log
    if log and hidden:
        line = ", ".join(f"{found[i][0]} ({found[i][1]})" for i in hidden)
        try:
            with open(log, "a", encoding="utf-8", errors="replace") as fh:
                fh.write(f"{datetime.datetime.now().astimezone().isoformat(timespec='seconds')}  {line}\n")
        except OSError as exc:
            print(f"program_names: the exact names are not written: {exc}", file=sys.stderr)
    return out


def shares(found, log=None):
    """[(name, percent of one core)] -> the Mac records' strings, "<name>:<percent>%"."""
    return [f"{name}:{share:.0f}%" for name, share in hide(found, log)]


def ps_lines(text, log=None):
    """The lines of `ps -Ao pcpu,pid,comm` as a file of the run may hold them; the heading stays."""
    rows = [line.split(None, 2) for line in text.splitlines()]
    at = [i for i, row in enumerate(rows) if len(row) == 3 and row[1].isdigit()]
    names = hide([(os.path.basename(rows[i][2]), f"{rows[i][0]}%") for i in at], log)
    lines = text.splitlines()
    for i, (name, _) in zip(at, names):
        lines[i] = f"{rows[i][0]:>5} {rows[i][1]:>6} {name}"
    return "".join(line + "\n" for line in lines)


_TOKEN = r'"(?:[^"\\]|\\.)*"'
_TOP = re.compile(r'("topProcesses"\s*:\s*)(\[(?:\s*' + _TOKEN + r"\s*,?)*\s*\]|" + _TOKEN + ")")


def windows_json(text, log=None):
    """A JSON file of the Windows job (windows/run_job.ps1, Get-TopProcesses: "<name> <processor seconds>") with the
    names a record may hold in its topProcesses lists; every other byte stays."""
    def clean(match):
        tokens = re.findall(_TOKEN, match[2])
        entries = [json.loads(token).rsplit(" ", 1) for token in tokens]
        found = [(entry[0], entry[1] if len(entry) > 1 else "") for entry in entries]
        new = hide(found, log)
        replaced = iter([token if a == b else json.dumps(f"{b[0]} {b[1]}".rstrip())
                         for token, a, b in zip(tokens, found, new)])
        return match[1] + re.sub(_TOKEN, lambda _: next(replaced), match[2])
    return _TOP.sub(clean, text)


def names_left(value):
    """The names in the topProcesses lists of a read JSON value that a record may not hold."""
    if isinstance(value, dict):
        top = value.get("topProcesses")
        top = [top] if isinstance(top, str) else top if isinstance(top, list) else []
        here = [name for name in (str(x).rsplit(" ", 1)[0] for x in top) if not (known(name) or name == OTHER)]
        return here + [name for child in value.values() for name in names_left(child)]
    return [name for child in value for name in names_left(child)] if isinstance(value, list) else []


def clean_windows_logs(folder, log=None):
    """Every *.json under a log folder of the Windows job, in place -> how many files changed. ValueError when a file
    still holds a name a record may not hold: it must not go on into results/."""
    changed = 0
    for path in sorted(Path(folder).rglob("*.json")):
        text = path.read_bytes().decode("utf-8", errors="surrogateescape")
        new = windows_json(text, log)
        if new != text:
            path.write_bytes(new.encode("utf-8", errors="surrogateescape"))
            changed += 1
        if '"topProcesses"' in new and names_left(json.loads(new.lstrip("\ufeff"))):
            raise ValueError(f"{path}: a program name is left in topProcesses; the file must not go into results/")
    return changed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("what", choices=["ps"], help="ps: read lines of `ps -Ao pcpu,pid,comm` and print them")
    parser.add_argument("--log", help=f"where the exact names go ({LOCAL_LOG} of the run's folder)")
    args = parser.parse_args(argv)
    sys.stdout.write(ps_lines(sys.stdin.read(), args.log))
    return 0


if __name__ == "__main__":
    sys.exit(main())
