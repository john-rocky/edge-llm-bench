"""What ./bench digest says of single numbers, for a tool that finds a lower number by a rule of its own and has it measured again
(scripts/regression_watch.py). The other rule decides what is measured again; what a person reads about it is said here, so that the two
never give different verdicts on the same records."""
import news
import records
from names import same_version, version_name
from regression_watch import regression_value
from render_dashboard import ctx_key
from words import day

NONE = "no verdict"
OPEN = "not decided yet"


def reader(results, run=()):
    """-> ask(series, campaign, engine, metric, value, older) -> {"word", "words", "worse"} for the records in `results`. run: the folders of the
    last run. series: one of regression_watch's; older: the version that it compares this number with. word: "slower", "lower" or "more
    memory" only where the digest says so, else what it says instead; words: the same with the reason; worse: is it one of these three? beside: were
    the two versions measured side by side for it? never: is this number of no version ever judged?"""
    lines = news.judged_lines(records.read(results), run)[0]

    def ask(series, campaign, engine, metric, value, older):
        found = [(line, p) for line in lines for p in line["every"]
                 if (line["device"], line["arm"], line["task"]) == (series["device"], series["arm"], series["task"])
                 and (p["sitting"], p["engine"], p["model_id"]) == (campaign, engine, series["model_id"])
                 and (not series.get("ctx") or not line["context"] or ctx_key(line["context"]) == series["ctx"])]
        # one folder can hold two files of a model
        line, point = min(found, key=lambda one: abs((regression_value(one[1], metric) or 0) - value), default=(None, None))
        # the digest has one number a night and version
        shown = line and next((p for p in line["points"] if (p["night"], p["engine"]) == (point["night"], point["engine"])), point)
        if not shown or not (regression_value(shown, metric) or metric == "prefill_tps"):
            return said(NONE, "./bench digest has no such number")
        step = news.verdict_on(line, shown, metric, older)
        return dict(in_words(metric, step, shown["engine"]), never=bool(step and step.get("never")), beside=bool(step and step.get("beside") and same_version(step["prev_engine"], older)))
    return ask


def said(word, reason="", worse=False):
    return {"word": word, "words": f"{word}: {reason}" if reason else word, "worse": worse}


def in_words(metric, step, engine):
    """The answer of a reader about a step or a mark of news.py."""
    verdict = step and step["verdict"]
    if not verdict:
        return said(NONE, "./bench digest does not compare these two")
    if verdict == "unlike":
        return said("not compared", ", ".join(step["why"]))
    if verdict == "open":
        return said(OPEN, ", ".join(why.replace("; ", ", ") for why in step["why"]))
    if verdict == "same":
        return said(NONE, "the version is the same")
    if verdict == "small":
        return said("no change")
    same = same_version(step["prev_engine"], engine)
    than = f"than in its run of {day(step['prev']['captured'], short=True)}" if same and step.get("prev") else f"than with {version_name(step['prev_engine'])}"
    beside = step.get("beside") or same
    worse = verdict == "slower"
    word = (("more memory" if worse else "less memory") if metric == "mem_peak_mb" else
            (("slower" if beside else "lower") if worse else "faster" if beside else "higher"))
    return {"word": word, "words": f"{word} {than}", "worse": worse}
