"""Exit codes shared by bench commands. The cloud-week timer reads its own codes."""

DONE, TROUBLE, NO_ANSWER, OPEN, CHANGED, STOPPED = 0, 1, 2, 3, 10, 130

MEANS = {
    DONE: "done, and nothing to look at",
    TROUBLE: "done, and something is wrong: a number differs, a version failed, a program is missing",
    NO_ANSWER: "no answer to rely on: an input cannot be used, nothing was measured, or a number is missing or must not be used",
    OPEN: "nothing to decide on: no number can be compared yet, or the record does not hold what was asked for",
    CHANGED: "done, and a number changed",
    STOPPED: "stopped with Ctrl-C",
}
