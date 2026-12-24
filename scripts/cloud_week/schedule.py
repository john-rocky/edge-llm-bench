#!/usr/bin/env python3
"""Start `./bench cloud-week` every night by itself, or stop doing so.

    ./bench cloud-week --install-schedule [--settings cloud-week.json]
    ./bench cloud-week --remove-schedule
    ./bench cloud-week --schedule-status

A Mac gets a launch agent of this user (~/Library/LaunchAgents), Linux a systemd timer of this user, and Linux without
one a line in this user's crontab. No administrator, no question. The command starts every night and ends at once while
the last run is younger than the days between runs, so a night on which the computer was off costs one day and not a
week. Putting the schedule in again replaces it, with the settings as they are then.
"""
import argparse
import json
import os
from pathlib import Path
import plistlib
import re
import shlex
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
LABEL = "com.edge-llm-bench.cloud-week"
UNIT = "edge-llm-bench-cloud-week"
MARK = f"# {UNIT}"
START = "01:00"
SCHEDULED = "EDGE_LLM_BENCH_SCHEDULED"  # tells the run on this Mac to keep to the hours of its settings
# What the command finds in a terminal and would miss in a scheduled start. Never a key or a token.
CARRIED = ("PATH", "HF_HOME", "HF_HUB_CACHE", "BENCH_MODELS_DIR", "CLOUDSDK_CONFIG")
GUARDED = ("Desktop", "Documents", "Downloads")  # folders macOS keeps from programs that nobody started by hand


def run(*command, text=None):
    """(exit code, what it printed) of a command; 127 when it is not here."""
    try:
        ran = subprocess.run(command, input=text, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60)
        return ran.returncode, ran.stdout.strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, str(exc)


def start_of(settings):
    """(hour, minute) of cloud-week.json; one start time counts for the whole command."""
    text, device = START, "this-mac"
    if settings.is_file():
        given = json.loads(settings.read_text())
        devices = given.get("devices", [])
        if "this-phone" in devices and "this-mac" not in devices:
            device = "this-phone"
        text = (given.get(device) or {}).get("start", START)
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(text)):
        raise ValueError(f"{settings.name}: {device} start is a time like 01:00, not {text!r}")
    return tuple(map(int, text.split(":")))


def carried():
    return {**{name: os.environ[name] for name in CARRIED if os.environ.get(name)}, SCHEDULED: "1"}


def command(settings):
    return [str(ROOT / "bench"), "cloud-week", "--settings", str(settings)]


# ---------------------------------------------------------------- one class per place
class LaunchAgent:
    name = "a launch agent of this user"

    def __init__(self, program=None, job="answers"):
        self.program = program
        self.label = f"com.edge-llm-bench.{job}" if program else LABEL
        self.file = Path.home() / "Library/LaunchAgents" / f"{self.label}.plist"
        self.log = Path.home() / "Library/Logs/edge-llm-bench" / (f"{job}.log" if program else "cloud-week.log")
        self.domain = f"gui/{os.getuid()}"

    def content(self, settings, hour, minute):
        # Interactive: macOS slows the processor and the disk for every other kind of job, and this one is timed.
        return plistlib.dumps({
            "Label": self.label, "ProgramArguments": self.program or command(settings), "WorkingDirectory": str(ROOT),
            "EnvironmentVariables": carried(), "StartCalendarInterval": {"Hour": hour, "Minute": minute},
            "ProcessType": "Interactive", "RunAtLoad": False,
            "StandardOutPath": str(self.log), "StandardErrorPath": str(self.log)}).decode()

    def install(self, settings, hour, minute):
        text = self.content(settings, hour, minute)
        self.log.parent.mkdir(parents=True, exist_ok=True)
        self.file.parent.mkdir(parents=True, exist_ok=True)
        run("launchctl", "bootout", f"{self.domain}/{self.label}")  # an earlier one; nothing to say when there is none
        old = self.file.read_text() if self.file.exists() else None
        self.file.write_text(text)
        code, said = run("launchctl", "bootstrap", self.domain, str(self.file))
        if code:
            self.file.unlink()
            if old is not None:  # the schedule that was there stays
                self.file.write_text(old)
                run("launchctl", "bootstrap", self.domain, str(self.file))
            raise ValueError(f"macOS did not take the launch agent ({said}). Log in at this Mac's own screen, "
                             "then run the command again.")
        notes = []
        for folder in GUARDED:
            if ROOT.is_relative_to(Path.home() / folder):
                notes.append(f"This checkout lies in ~/{folder}. macOS keeps programs that start by themselves out of "
                             "that folder: move the checkout to another one, or the nights stay empty.")
        notes.append("The Mac must be on, plugged in and logged in at that time. To let it wake from sleep: "
                     f"sudo pmset repeat wakeorpoweron MTWRFSU {(hour * 60 + minute - 5) % 1440 // 60:02d}:"
                     f"{(minute - 5) % 60:02d}:00")
        notes.append("A Mac holds one repeating wake-up: this command replaces one of your own (pmset -g sched shows it).")
        return notes

    def remove(self):
        there = self.file.exists()
        run("launchctl", "bootout", f"{self.domain}/{self.label}")
        self.file.unlink(missing_ok=True)
        return there

    def status(self):
        code, said = run("launchctl", "print", f"{self.domain}/{self.label}")
        if code or not self.file.exists():
            return None
        last = re.search(r"last exit code = (.*)", said)
        runs = re.search(r"\bruns = (\d+)", said)
        return (f"started {runs[1] if runs else '?'} times since the last login, last exit code "
                f"{last[1] if last else 'unknown'}")

    def show_log(self):
        return f"tail -n 40 {shlex.quote(str(self.log))}"


class SystemdTimer:
    name = "a systemd timer of this user"

    def __init__(self):
        folder = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd/user"
        self.file, self.service = folder / f"{UNIT}.timer", folder / f"{UNIT}.service"

    @staticmethod
    def works():
        return run("systemctl", "--user", "show-environment")[0] == 0

    def install(self, settings, hour, minute):
        def quoted(text):  # systemd's own quoting: % starts a specifier, $ a variable
            escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
            return f'"{escaped}"'
        old = {file: file.read_text() for file in (self.file, self.service) if file.exists()}
        self.file.parent.mkdir(parents=True, exist_ok=True)
        environment = "".join(f"Environment={quoted(f'{k}={v}')}\n" for k, v in carried().items())
        words = " ".join(quoted(word.replace("$", "$$")) for word in command(settings))
        self.service.write_text(f"[Unit]\nDescription=edge-llm-bench weekly run\n\n[Service]\nType=oneshot\n"
                                f"WorkingDirectory={str(ROOT).replace('%', '%%')}\n{environment}ExecStart={words}\n")
        self.file.write_text(f"[Unit]\nDescription=edge-llm-bench weekly run, looked at every night\n\n[Timer]\n"
                             f"OnCalendar=*-*-* {hour:02d}:{minute:02d}:00\nPersistent=true\n\n[Install]\n"
                             "WantedBy=timers.target\n")
        for words in (("daemon-reload",), ("enable", "--now", self.file.name)):
            code, said = run("systemctl", "--user", *words)
            if code:
                self.remove()
                if old:  # the schedule that was there stays
                    for file, text in old.items():
                        file.write_text(text)
                    run("systemctl", "--user", "daemon-reload")
                    run("systemctl", "--user", "enable", "--now", self.file.name)
                raise ValueError(f"systemctl --user {' '.join(words)}: {said}")
        return ["To let it run while you are logged out: loginctl enable-linger"]

    def remove(self):
        there = self.file.exists()
        if there:
            run("systemctl", "--user", "disable", "--now", self.file.name)
        for file in (self.file, self.service):
            file.unlink(missing_ok=True)
        if there:
            run("systemctl", "--user", "daemon-reload")
        return there

    def status(self):
        if not self.file.exists():
            return None
        said = run("systemctl", "--user", "show", self.service.name, "-p", "ExecMainStatus", "--value")[1]
        when = run("systemctl", "--user", "show", self.file.name, "-p", "LastTriggerUSec", "--value")[1]
        return f"last start {when or 'never'}, last exit code {said or 'unknown'}"

    def show_log(self):
        return f"journalctl --user -u {UNIT} -n 40"


class Crontab:
    name = "a line in this user's crontab"

    def __init__(self):
        self.file = "crontab -l"
        state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        self.log = state / "edge-llm-bench/cloud-week.log"

    @staticmethod
    def lines():
        code, said = run("crontab", "-l")
        return said.splitlines() if not code else []

    def write(self, lines):
        code, said = run("crontab", "-", text="".join(line + "\n" for line in lines))
        if code:
            raise ValueError(f"crontab: {said}")

    def install(self, settings, hour, minute):
        self.log.parent.mkdir(parents=True, exist_ok=True)
        words = [f"{k}={shlex.quote(v)}" for k, v in carried().items()] + [shlex.join(command(settings))]
        # cron takes a % for the end of the line
        line = f"cd {shlex.quote(str(ROOT))} && {' '.join(words)} >> {shlex.quote(str(self.log))} 2>&1".replace("%", "\\%")
        self.write([x for x in self.lines() if not x.endswith(MARK)] + [f"{minute} {hour} * * * {line} {MARK}"])
        return []

    def remove(self):
        old = self.lines()
        left = [line for line in old if not line.endswith(MARK)]
        if left != old:
            self.write(left)
        return left != old

    def status(self):
        return "cron keeps no exit code: read the log" if any(x.endswith(MARK) for x in self.lines()) else None

    def show_log(self):
        return f"tail -n 40 {shlex.quote(str(self.log))}"


def place():
    """Where a schedule belongs on this computer."""
    if sys.platform == "darwin":
        return LaunchAgent()
    if SystemdTimer.works():
        return SystemdTimer()
    if shutil.which("crontab"):
        return Crontab()
    raise ValueError("this computer has neither systemd for users nor cron: start ./bench cloud-week every night with "
                     "what it has instead")


def size_of(folder):
    return sum(file.stat().st_size for file in folder.rglob("*") if file.is_file() and not file.is_symlink())


def left_behind(log):
    """The lines about what a week put on this Mac and what stays there without its schedule."""
    import compare
    import mac_list
    import this_mac
    hub, (anchor, items, _) = compare.hub_cache(), this_mac.read_list(mac_list.CELLS)
    repos = {file["repo"] for item in items for file in item.files} | {anchor.split()[2]}
    models = [folder for repo in sorted(repos) if (folder := hub / ("models--" + repo.replace("/", "--"))).is_dir()]
    out = ["If you let the Mac wake up for it: sudo pmset repeat cancel",
           "That cancels every repeating wake-up of this Mac, also one of your own (pmset -g sched shows them)."]
    for what, paths in (("the model files of the list. Other programs may use them too", models),
                        ("the benchmark programs", [ROOT / ".build/downloaded", this_mac.mac_program.beside_root(ROOT)]),
                        ("the work folder", [this_mac.WORK]), ("the log", [log])):
        paths = [path for path in paths if path.exists()]
        if paths:
            size = sum(size_of(path) if path.is_dir() else path.stat().st_size for path in paths)
            out += [f"Still on the disk, {size / 1e9:.1f} GB: {what}. To delete:", f"  rm -r {shlex.join(map(str, paths))}"]
    return [*out, "Your results stay where cloud-week.json puts them."]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    what = parser.add_mutually_exclusive_group(required=True)
    for name in ("--install-schedule", "--remove-schedule", "--schedule-status"):
        what.add_argument(name, action="store_true")
    parser.add_argument("--settings", type=Path, default=ROOT / "cloud-week.json")
    args = parser.parse_args(argv)
    settings = args.settings.expanduser().absolute()
    try:
        where = place()
        if args.install_schedule:
            if not settings.is_file():
                raise ValueError(f"there are no settings yet: {settings}")
            hour, minute = start_of(settings)
            notes = where.install(settings, hour, minute)
            print(f"Put in, {where.name}: {where.file}")
            print(f"Starts every night at {hour:02d}:{minute:02d} and measures when a week is due.")
            print(f"The last run: {where.show_log()}")
            print("Take it out: ./bench cloud-week --remove-schedule")
            print("\n".join(notes), end="\n" if notes else "")
        elif args.remove_schedule:
            there = where.remove()
            print(f"Taken out: {where.file}" if there else "There was no schedule.")
            if there and isinstance(where, LaunchAgent):
                print("\n".join(left_behind(where.log)))
        else:
            state = where.status()
            print(f"There is a schedule, {where.name}: {where.file}\n{state}\nThe last run: {where.show_log()}" if state
                  else "There is no schedule.")
            return 0 if state else 1
    except (OSError, ValueError) as exc:
        print(f"cloud-week: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
