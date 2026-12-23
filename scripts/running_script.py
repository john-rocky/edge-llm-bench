"""Which script a process runs, read from its argv text as `ps` prints it. One rule for two questions: does a driver or a
capture run on this computer (dashboard_job.pgrep), does a sitting run from this checkout (dashboard_post.driver_script).

A process runs its program, or, when that is an interpreter, the first word behind the interpreter's flags. A name anywhere
else in the line is text: an ssh client whose remote command names run_cell.py, an editor, a grep, a text given to a program. A
wrapper (gtimeout, a shell given its program with -c) is none either: what it started has a line of its own.

`ps` prints a blank inside a path like the ones between the words. So where the first word is no file and the line names a
script that is looked for, the path is taken as far as there is a file of that name on this computer.
"""
import itertools
import os
import re
import subprocess

INTERPRETER = re.compile(r"^(?:(?P<python>python[0-9.]*|Python)|(?P<shell>bash|sh|zsh)|(?P<env>env))$")
# one-letter flags whose value is the next word (python3 -X dev, bash -eo pipefail, env -u NAME), and the long ones
VALUE = {"python": "XW", "shell": "oO", "env": "uCP"}
LONG_VALUE = {"python": ("--check-hash-based-pycs",), "shell": ("--rcfile", "--init-file"), "env": ("--unset", "--chdir")}
# with one of these there is no script: the program is the text of -c, a module, or what comes on stdin
NO_SCRIPT = {"python": "cm", "shell": "cs", "env": ""}


GAP = "\0"      # a blank inside a path, while the text is split


def script_words(args, names=(), cwd=None):
    """The words of an argv text from the script the process runs on: [script, its arguments...], [] when it runs none. NAMES: the
    files that are looked for; one of them may lie under a path with a blank. CWD() gives the process's working directory."""
    words = _words(args)
    if not any(name in args for name in names) or (words and os.path.basename(words[0]) in names):
        return words
    text = whole_path(args, 0, None)            # the program, an interpreter mostly; a bare name is a command, no path
    words = _words(text)
    if words and len(words) < len(text.split()):
        text = whole_path(text, [m.start() for m in re.finditer(r"\S+", text)][-len(words)], cwd)
        words = _words(text)
    return [w.replace(GAP, " ") for w in words]


def whole_path(text, at, cwd):
    """TEXT with the blanks inside the path that begins at AT as GAPs, when a file is there; without a file as it is."""
    if not text.startswith("/", at) and not cwd:
        return text
    folder = "/" if text.startswith("/", at) else cwd() or "/"
    for word in itertools.islice(re.finditer(r"\S+", text[at:]), 12):
        path = text[at:at + word.end()]
        if os.path.isfile(os.path.join(folder, path)):
            return text[:at] + path.replace(" ", GAP) + text[at + word.end():]
    return text


def process_cwd(pid):
    """A live process's working directory (/proc on Linux, lsof on macOS), or None."""
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        pass
    try:
        p = subprocess.run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"], capture_output=True,
                           text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return next((ln[1:] for ln in p.stdout.splitlines() if ln.startswith("n/")), None)


def _words(args):
    toks = args.split()
    i = 0
    while i < len(toks):
        found = INTERPRETER.match(os.path.basename(toks[i]))
        if not found:
            return toks[i:]
        kind = found.lastgroup
        i += 1
        while i < len(toks):
            t = toks[i]
            if t == "-" and kind == "python":       # the program comes on stdin
                return []
            flag = t.startswith("-") or (kind == "shell" and t.startswith("+"))
            if not flag and not (kind == "env" and "=" in t):
                break
            i += 1
            if t == "--" or (t == "-" and kind == "shell"):
                break
            if not flag or t.startswith("--"):
                i += t in LONG_VALUE[kind]
                continue
            for n, letter in enumerate(t[1:], 2):
                if letter in NO_SCRIPT[kind]:
                    return []
                if letter in VALUE[kind]:
                    if kind == "shell":             # each o of a cluster takes a word, the other letters go on
                        i += 1
                        continue
                    i += n == len(t)                # its value is the rest of this word, or the next one
                    break
    return []


def runs(args, name, cwd=None):
    """Whether the process with this argv text runs `name`: a script or program by the end of its path ("run_cell.py",
    "scripts/ortgenai_mac.py"), with the words that follow it when there are some ("yardstick run")."""
    program, *rest = name.split()
    words = script_words(args, (os.path.basename(program),), cwd)
    return bool(words) and ("/" + words[0]).endswith("/" + program) and words[1:1 + len(rest)] == rest
