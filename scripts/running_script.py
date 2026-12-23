"""Which script a process runs, read from its argv text as `ps` prints it. One rule for two questions: does a driver or a
capture run on this computer (dashboard_job.pgrep), does a sitting run from this checkout (dashboard_post.driver_script).

A process runs its program, or, when that is an interpreter, the first word behind the interpreter's flags. A name anywhere
else in the line is text: an ssh client whose remote command names run_cell.py, an editor, a grep, a text given to a program. A
wrapper (gtimeout, a shell given its program with -c) is none either: what it started has a line of its own.

The words of the text are split at blanks, so a script or an interpreter under a path with a blank in it is not recognized.
"""
import os
import re

INTERPRETER = re.compile(r"^(?:(?P<python>python[0-9.]*|Python)|(?P<shell>bash|sh|zsh)|(?P<env>env))$")
# one-letter flags whose value is the next word (python3 -X dev, bash -eo pipefail, env -u NAME), and the long ones
VALUE = {"python": "XW", "shell": "oO", "env": "uCP"}
LONG_VALUE = {"python": ("--check-hash-based-pycs",), "shell": ("--rcfile", "--init-file"), "env": ("--unset", "--chdir")}
# with one of these there is no script: the program is the text of -c, a module, or what comes on stdin
NO_SCRIPT = {"python": "cm", "shell": "cs", "env": ""}


def script_words(args):
    """The words of an argv text from the script the process runs on: [script, its arguments...], [] when it runs none."""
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


def runs(args, name):
    """Whether the process with this argv text runs `name`: a script or program by the end of its path ("run_cell.py",
    "scripts/ortgenai_mac.py"), with the words that follow it when there are some ("yardstick run")."""
    words = script_words(args)
    program, *rest = name.split()
    return bool(words) and ("/" + words[0]).endswith("/" + program) and words[1:1 + len(rest)] == rest
