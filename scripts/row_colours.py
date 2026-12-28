"""The colours of a row: green, grey and the sign ※, for every surface that marks a number (the tables, ./bench compare, the page). This is the one
place that decides them. render_leaderboard.py says which of two numbers is ahead and how well that is known; here is only what is painted.
How far apart two numbers may be and still have one colour stands in methodology/widths.tsv (widths.py)."""
import collections
import itertools
import re
from fractions import Fraction

import colour_evidence
import prompt_clock
import run_flags
import widths

NUMBERS = widths.NUMBER     # memory has no colours
CLEAR = 5       # % between two numbers of one colour that need no word
WIDE = "the same file moves this much from launch to launch on this kind of device"
UNTIMED, NOT_TIMED = "estimated: the first word was not timed in this run", "first output token was not timed"
OTHER_RUNS = "estimated from other runs, so it can be off: the first word was not timed in this run"       # nobody knows how much longer it may have taken
ONE_STEP = "the first word was not timed in this run"       # the same where only an average reply step is known: the number is the sure end
PROMPT_WORDS = "LiteRT-LM's repeated token"      # beside another runtime's number that has no colour for it
PROMPT_COLOUR = "LiteRT-LM read one repeated token here, and with a text this number might gain or lose green"
# A few words for a note below a table: the beginning of a reason (not_ranked, undecided) and what the note says of it
NOTE_WORDS = (
    ("one side read the prompt in a step that our program set", "different MLX prompt step"),
    ("MLX_SDPA_D512_MIN_KL=", "MLX with one non-default setting"),
    ("other programs ran beside", "other programs ran beside it"), ("the model files are not known", "bits not known"),
    ("measured on different days", "measured on different days"), ("measured in different sessions", "measured in different sets of runs"),
    ("not the same context length", "different context lengths"), ("the context length was not recorded", "context length not recorded"),
    ("not timed in the same state", "timed in different states"), ("taken in unlike states", "timed in different states"), ("not the number of threads", "other number of threads"),
    ("not the same wording", "different wordings of the text"), ("the model file of one side is not published", "a file nobody can download"),
    ("an older export", "an older model file"), ("a model file made for one context length", "a file for one length"),
    ("llama.cpp ran its general Android build", "another build not tried"), ("llama.cpp may be faster here with", "another file not tried"),
    ("a model file runs with the context length", "different context lengths"), ("the context length that a model file runs with", "context length not recorded"),
    *((f"{start}LiteRT-LM's own benchmark repeats one token", "its prompt repeats one token") for start in ("", "too high, ", "too short, ")),
    ("more threads than cores", "more threads than cores"), ("a release that reads a long prompt", "slow release for long prompts"),
    ("still rising", "still getting faster"),
    ("whether anybody can download", "file perhaps not public"), ("each of the launches of one side also built", "built its cache each time"),
    ("the faster side leaves", "time missing from the call"), ("by the wall clock", "the wall clock gives too little lead"),
    ("the slower side lost speed", "slower from pass to pass"),
    ("the two clocks of one side's reply disagree", "two clocks do not agree"),
    ("the launches of one side are not one build", "more than one build"), ("one side thinks before it answers", "one side thinks first"),
    ("one engine keeps the tag", "first words counted differently"), ("no reply of", "first words counted differently"),
    ("measured with a single launch", "too few starts"), ("one side has fewer than", "too few runs"),
    ("its library misreads this phone's cache", "slow release for long prompts"), ("too low: run with", "more threads than cores"),
    ("it started a new engine for every pass", "a new engine every pass"), ("the reply slows as the context fills", "slows as the text grows"),
    ("the side with the higher prompt speed was not ahead", "first word says otherwise"), ("MLX 0.33.0 repairs a slow step", "newer version not measured"),
    ("another public form of", "another form measured faster"), ("MLX's Python package writes faster", "another form writes faster"), ("a Q4_0 file of the same model", "another file runs faster"), ("one side has a single launch", "a single start"), ("a model of 12 GB or more", "not measured in turns"),
    ("the size of a model file is not known", "not measured in turns"), ("the reply had not the same number", "replies of different lengths"),
    ("a reply ended before", "a reply ended early"), ("a reply was longer", "a reply ran too long"), ("the prompt had not the same number", "prompts of different lengths"),
    ("it is not known where this runtime's prompt clock stops", "prompt clock not known"),
    ("the number of the prompt's tokens", "token count not recorded"), ("the number of the reply's tokens", "token count not recorded"),
    ("the first token was not timed by the same clock", "timed by different clocks"),
    ("the phone was already hot when a counted run began", "phone was hot"),
    ("a launch did not start at the heat state nominal", "started warm"),
    ("the processor's clock at the start was not recorded", "CPU clock at the start not recorded"),
    ("the processor's clock was already lowered at the start", "CPU clock already lowered at the start"),
    ("the lab phone did not hold the processor's clock alike", "CPU clock not held alike"),
    # Which file or form the comparison reads, and what has actually been tried
    ("another form of ", "the comparison uses another form"), ("a slower form of ", "a slower form of the same runtime"),
    ("a faster public form of ", "a faster form is known"), ("a newer public version of ", "newer version not measured"),
    ("the two model files are not alike", "different or unknown bits"),
    ("the faster file is ", "another file runs faster"), ("a slower file of this model", "another file runs faster"),
    ("a lighter file of this model with fewer right answers", "fewer right answers than MLX's"),
    ("a lighter file of this model than MLX's, and MLX's file has too few", "too few right answers to compare"),
    ("a lighter file of this model than MLX's, and the model is not asked", "model not asked for right answers"),
    ("a lighter file of this model", "right answers not yet compared"),
    ("a heavier file of this model", "a heavier model file"), ("an earlier file of this model", "an older model file"),
    ("a file of this model whose replies fail", "replies failed the text check"),
    ("a file of this model that is not published", "a file nobody can download"),
    ("a file of this model that is not known to be published", "file perhaps not public"),
    ("this file is not published", "a file nobody can download"),
    ("llama.cpp may run faster here with", "another file not tried"),
    ("our own build; the maker's package is faster", "the maker's package ran faster"),
    ("our own build; the maker's package has not been measured", "the maker's package not tried here"),
    ("our own build; Google's Windows package has not been measured", "Google's package not tried here"),
    ("our own build; in a trial with two Qwen3 models", "Google's package ran faster in a trial"),
    ("our own build", "our own build"), ("the maker's own package ", "the maker's package ran faster"),
    ("a build that is in no numbered release", "no numbered release"),
    ("whose build a number shows is not certain", "build uncertain"),
    ("llama.cpp loaded a CPU library from another build", "CPU library from another build"),
    ("nothing shows which CPU library", "CPU library not recorded"),
    ("not measured any more: the model file is larger", "file too large for this phone"),
    # Runs and their timing
    ("two sets of runs", "measured in different sets of runs"),
    ("not measured in turns", "not measured in turns"), ("the runs did not take turns", "not measured in turns"),
    ("from the set of runs of ", "order from an earlier set of runs"),
    ("different rests before", "different rests between runs"), ("not computed at the same place", "different processors"),
    ("not the same kind of number", "different repetitions counted"),
    ("one side was measured by the Mac and iPhone program", "an older test app on one side"),
    ("compared at a context of ", "compared at one context length"),
    ("the runs of the two overlap", "the runs overlap"), ("the starts of the two overlap", "the runs overlap"),
    ("the runs of this number lie far apart", "the runs lie far apart"),
    ("one program has read twice as fast", "the runs lie far apart"),
    ("one side slowed down during its runs", "slowed down in this run"),
    ("one side did not hold its speed", "slowed down in this run"), ("the reply fell in ", "reply slowed down"),
    ("the speeds of one side do not fit", "two clocks do not agree"),
    ("llama.cpp's clock in the test app was wrong", "wrong prompt clock"),
    ("this runtime's own clock starts after", "the clock started late"),
    ("a LiteRT-LM run does not say how many tokens", "token count not recorded"),
    ("llama.cpp's request took longer", "time missing from the call"),
    ("LiteRT-LM's log does not say how long", "first step not timed separately"),
    (prompt_clock.NOT_TIMED, "first word not timed"), (UNTIMED, "first word not timed"),
    ("too few prompt tokens", "too few prompt tokens"),
    ("the reply did not start at the same place", "only one reply followed a prompt"),
    ("the two sides differ in how they use a helper model", "a helper model used in another way"),
    ("these runs belong to the table with and without a helper model", "a test of a helper model"),
    ("one side took the likeliest token", "tokens chosen differently"), ("tokens drawn at random", "tokens drawn at random"),
    ("LiteRT-LM read one repeated token here", "read a repeated token"),
    ("after allowing for the extra time of the side that drew", "too near after allowing for the draw"),
    # The machine and what else ran on it
    ("heat at the start", "started warm"), ("heat at the end", "ended warm"),
    ("other programs kept up to", "other programs ran beside it"),
    ("the cores were not recorded", "CPU cores not recorded"), ("not started on the same cores", "different CPU cores"),
    ("an engine ran on other cores", "ran on other CPU cores"), ("the number of threads was not recorded", "thread count not recorded"),
    ("too low, more threads than cores", "more threads than cores"),
    ("one of the two phones is in a device lab", "different phones"),
    ("not known to be measured inside one job", "possibly different lab phones"),
    ("a run started with less than 20", "low battery at the start"), ("the slower side started warmer", "the slower side started warmer"),
    ("how warm the phone was at the start", "starting temperature not recorded"),
    ("the clock's ceiling fell", "CPU clock limit fell"), ("the lab's phone started with", "CPU clock limited at the start"),
    ("◇ cpu-capped", "CPU clock limited"), ("⚠ cpu-capped", "CPU clock limited"),
    ("⚠ the clock's ceiling fell", "CPU clock limit fell"), ("⚠ the lab's phone started with", "CPU clock limited at the start"),
    ("each of these launches also built", "built its cache each time"),
    ("every launch built the engine's file cache", "built its cache each time"),
    ("every launch prepared the model's weights", "prepared the weights each time"),
    ("every launch compiled its GPU programs", "compiled GPU programs each time"),
    ("too high, the launch built its weight cache", "built its weight cache too"),
    ("this launch built the engine's weight cache", "built its weight cache too"),
    ("the records of the Mac before 25 November", "weight cache built or not: unknown"),
    ("in the tests of a set length", "a new engine for each run"),
    # What the replies say
    ("the reply ended after ", "a reply ended early"), ("the reply was longer than", "a reply ran too long"),
    ("one reply went round in circles", "the reply repeats itself"),
    ("a reply repeats itself or does not address", "repetition or an off-topic reply"),
    ("the reply was empty or only broken", "empty or broken reply"), ("the reply was the same word", "one word repeated"),
    ("only the first 200 characters", "only the start of the reply was kept"),
    ("the reply never mentions what was asked", "off-topic reply"), ("the reply does not answer", "no answer to the question"),
    ("the reply does not fit the recording or the image", "reply does not fit the input"),
    ("the reply uses almost no word", "few words from the question"),
    ("the 300 questions were asked with", "answers checked with another program or version"),
    ("the 300 questions were matched by", "file matched by name only"),
    ("prompt in steps set by the test app", "the test app set the prompt steps"),
    ("the same file moves this much", "the same file varies between runs"))
NOTE_WORDS = tuple(sorted(NOTE_WORDS, key=lambda pair: -len(pair[0])))

# Reasons with a number or a runtime name before the words that distinguish them.
NOTE_PATTERNS = (
    (r"a faster public form of .+? is known; it has not been measured here yet", "a faster form not measured here"),
    (r"a faster public form of .+? is known; this number was not measured in it", "another form measured faster"),
    (r"another public form of .+? is a lighter file that has not been run here", "lighter file not run here"),
    (r"another public form of .+? may be ", "another form may be faster"),
    (r"no more than \d+(?:\.\d+)?\s*% apart", "too near to tell"),
    (r"(?:measured )?with \d+ launch(?:es)? on one side", "too few starts"),
    (r"\d+ of the \d+ replies had not ended", "replies cut at the limit"),
    (r".+?'s reply is that of the second pass alone", "only the second run counted"),
    (r".+?'s first token may have come", "first words counted differently"),
    (r".+? reserved the (?:longer|shorter) context", "different context lengths"),
)

BUILT_CACHE = "each of the launches of one side also built the engine's file cache"
# Reasons between two numbers that _of_itself says of the one they concern
SAID_OF_ONE = ("a reply repeats itself", "one reply went", "the clock's ceiling fell", "older version")
MANY = {"decode_tps": "reply speeds", "prefill_tps": "prompt speeds", "ttft_ms": "times to the first word"}
FILE_COLOURS = "the colours depend on the file"
GREEN_LEGEND = ("Green and bold: the fastest number of the row, and every number too close to it to call. "
                "How close depends on the machine and the task.")
COLOUR_NOTES = ("A row with one number has no green. The colours read one build per runtime and processor. "
                "Green goes by the numbers shown. Where a measurement here could take it away, a note says so. "
                "A ※ leads to the reason below the table. Grey means the number is out of the comparison.")


class RowMarks(collections.namedtuple("RowMarks", "marks why notes note pairs wide uncompared reasons days", defaults=((), (), None))):
    """Colours and notes of an ordinary row."""
    __slots__ = ()
    files = None


FileRowMarks = collections.namedtuple("FileRowMarks", (*RowMarks._fields, "files"))


def note_words(why):
    """The short words of a note below the table for one reason of row_marks; the whole reason belongs to the end of the page."""
    # The page capitalises the first word of a whole reason. Keep the rest, including names, as written.
    small = why[:1].lower() + why[1:]
    # beyond_conditions puts the actual differences inside the brackets.
    if small.startswith("not measured alike ("):
        return note_words(small.partition(" (")[2].partition("); ")[0].removesuffix(")"))
    # order_notes prefixes Android marks and heat readings with the runtime's name.
    mark = small.partition(": ")[2]
    if mark.startswith(("heat at the ", "◇ cpu-capped", "⚠ cpu-capped", "⚠ the clock's ceiling", "⚠ the lab's phone")):
        return note_words(mark)
    if _of_bits(small):
        return "files of different bits"
    if small.startswith(board.SCATTER):
        return "the runs lie far apart"
    if small.startswith(board.NEAR_FIRST):
        return "too near to tell"
    for pattern, says in NOTE_PATTERNS:
        if re.match(pattern, small):
            return says
    for begins, says in NOTE_WORDS:
        if small.startswith(begins) or why.startswith(begins):
            return says
    beginning, *more = re.split(r"; | \(|: |\. ", small, maxsplit=1)
    if beginning == "not measured the same way" and more:
        return note_words(more[0].removesuffix(")"))
    return beginning


def width(plat, where, metric, task="", device=""):
    """Return the largest percentage difference that counts as a tie for colour.
    An NPU of a published phone without its own line uses the GPU line. Skip comparisons without a width or above 100 %."""
    at = "GPU" if where == "NPU" and not widths.local_phone(plat, device) and widths.line(plat, where, metric, task, device) is None else where
    percent = widths.width(plat, at, metric, task, device)
    return None if percent is None or percent > 100 else Fraction(str(percent))


def row_legend(task="", device=""):
    """The words that explain the green, grey and the mark beside a number."""
    return f"{GREEN_LEGEND} {COLOUR_NOTES}"


# The page gives these builds a column of their own. An integrated GPU is a different processor.
BUILD_COLUMNS = {
    "llama.cpp (general build)": "llama.cpp",
    "llama.cpp (CUDA)": "llama.cpp",
    "LiteRT-LM (XNNPACK)": "LiteRT-LM",
    "LiteRT-LM (YNNPACK)": "LiteRT-LM",
    "LiteRT-LM (litert-lm-gpu)": "LiteRT-LM",
    "llama.cpp-cuda": "llama.cpp-gpu",
    "litert-lm-cpu-xnnpack": "litert-lm-cpu",
    "litert-lm-cpu-ynnpack": "litert-lm-cpu",
}


def colour_forms(plat, task, line, ineligible=()):
    """Words for columns which are visible but do not represent a runtime in the colours."""
    skipped = {k: a["other_file"] for k, (_, a) in line.items() if a.get("other_file")}
    groups = collections.defaultdict(list)
    for k, (arm, a) in line.items():
        name = BUILD_COLUMNS.get(k, k)
        if k not in skipped and (k in BUILD_COLUMNS or k in BUILD_COLUMNS.values()):
            groups[name, board.place(plat, arm)].append(k)
    for (name, _), keys in groups.items():
        if len(keys) < 2:
            continue
        def can_lead(k):
            arm, a = line[k]
            return (k not in ineligible and not board.release_mark(a) and not board._not_public(a)
                    and not board._older(plat, arm, a))
        choices = [k for k in keys if can_lead(k)] or keys
        seconds, words = board._task_seconds(plat, task, {k: line[k][1] for k in choices})
        read = min(choices, key=lambda k: (seconds.get(k, 0), k != name, k))
        for k in keys:
            if k != read:
                shown = board.runtime_name(line[read][0]) if read == name else read
                if read == "llama.cpp" and "llama.cpp (general build)" in keys:
                    shown = "the Snapdragon build of llama.cpp"
                skipped[k] = (f"another build of {board.runtime_name(line[k][0])}; "
                              f"the colours read {shown}{words if len(choices) > 1 and seconds else ''}")
    return skipped


def row_marks(plat, task, line, metric="decode_tps", digits=2, outside=None, unlike=None, estimate=None, *,
              forms=None, spans=None, evidence=True, display_digits=None, file_places=()):
    """The colours of one row. Only numbers of one processor are held against each other. line: {key: (arm, arm_row result)}, every number that the
    row shows for this metric. estimate: {key: value}, the one number by which a prompt speed is painted whose first word was not timed and which the
    table prints as a range; without it such a number goes by ordered_number, never by its upper end.
    -> RowMarks(marks, why, notes, note, pairs, wide, uncompared, reasons, days).
    marks: {key: "best" (green) or "grey"}. Green: no other number is better by more than the width. A whole row within the width is green.
    Measured doubts get a note. An open slow end rules out that number's green. A change of build that moves a green rules out green for this speed.
    One number alone has no colour, and memory has none.
    A number that LiteRT-LM read from its repeated token may have gained from it (_without_the_gain). Green stands only where it holds
    whatever it gained, from nothing up to that. Where green depends on the gain, the number of LiteRT-LM is grey, and another runtime's
    number has no colour but a ※. A number that could never be green stays ordinary.
    why: {key: reason} of each grey number: _wrong_itself, or `outside`: {key: why}, what a caller knows. It takes no colour from the others.
    A colour that order() and about_the_same() do not carry stays, and a ※ says so, with (a few words for below the table, the whole reason for the end
    of the page). notes: {key: [such pairs]}, the ※ beside a number, for what concerns that number alone: other bits, other programs, a file that nobody
    can download, an older version, a reply that repeats itself, an estimate, or `unlike`: {key: why}, a caller's own words. note and wide: one such pair
    or None, the ※ beside the model's name, for what concerns the row: note, as two days; wide, where two green numbers are more than 5 % apart. days is a third one, for a caller
    who knows that numbers of the row are of two sets of runs (standings.visible_marks). FileRowMarks adds a pair for colours that depend on the public files in front.
    file_places: processors where the page will remove green for file choice. No doubt here rests on those colours.
    table_note takes out what holds for most rows of a table.
    uncompared: sentences, () = none: where width() is None, the numbers of that processor have no colour but grey, no order and no reason for a ※ of the
    row; table_note says such a sentence once. reasons: the few words of every reason for the row, note's own first; so table_note calls no row an exception
    that has the reason too.
    pairs: {(key, key): "order", "same" or "numbers" = by the numbers only}, both ways round. Sentences and counts about runtimes come from these and
    never from the colours."""
    outside, unlike, estimate = outside or {}, unlike or {}, {k: v for k, v in (estimate or {}).items() if v is not None}
    shown = {k: v for k, one in line.items() if metric in NUMBERS and (v := painted(plat, task, one, metric, estimate.get(k)))}
    precision = display_digits if display_digits is not None else digits
    value = {k: colour_evidence.printed_value(v, precision) for k, v in shown.items()}
    forms = colour_forms(plat, task, line, outside) if forms is None else forms
    judged = board.settled(plat, task, {k: line[k] for k in value})
    why = {k: reason for k in judged if (reason := outside.get(k) or _wrong_itself(plat, task, judged[k], metric))}
    marks, notes, pairs, of_row, others, wide = dict.fromkeys(why, "grey"), {}, {}, collections.Counter(), collections.Counter(), None
    uncompared, rows = (), collections.defaultdict(list)
    for key in judged:
        if key not in why:
            rows[board.place(plat, line[key][0])].append(key)
    doubts = {}
    for where, keys in rows.items():
        note_colours = set()
        own = {k: ([(unlike[k], unlike[k])] if k in unlike else []) + _of_itself(plat, task, judged[k], metric, k in estimate) for k in keys}
        if len(keys) > 1:
            device = judged[keys[0]][1].get("device", "")
            if (percent := width(plat, where, metric, task, device)) is None:
                uncompared += (f"The {MANY[metric]} on the {where} are not compared: two runs of the same file differ too much there.",)
                pairs.update(dict.fromkeys(itertools.permutations(keys, 2), "numbers"))
                notes.update({k: said for k, said in own.items() if said})
                continue
            without = _without_the_gain(plat, task, judged, keys, value, metric)
            sure = _sure_colours(keys, value, without, metric, percent)
            for k in [k for k in keys if k not in sure]:
                if k in without:
                    why[k], marks[k] = board.PROMPT_COST, "grey"
                    keys.remove(k)
                    del own[k]
                else:
                    own[k].append((PROMPT_WORDS, PROMPT_COLOUR))
            # Exclude other builds from green after checking the repeated-token readings.
            read = [k for k in keys if k not in forms]
            if any(k in forms for k in keys):
                sure = (_sure_colours(read, value, {k: v for k, v in without.items() if k in read}, metric, percent)
                        if len(read) > 1 else {})
            colours = {k: "best" for k in read if sure.get(k) == "best"}
            if evidence and colours and len(read) > 1:
                row_values = {k: value[k] for k in read}
                compared = {k: judged[k] for k in read}
                effects, personal = colour_evidence.collect(board, plat, task, where, compared,
                                                            {k: colour_evidence.exact(shown[k]) for k in read}, metric, spans or {})
                found = colour_evidence.rounded_effects(effects, precision)
                measured = {k: [e for e in some if e.kind != colour_evidence.ANOTHER_FILE] for k, some in found.items()}
                kept = colour_evidence.surviving(colours, row_values, measured, metric, percent)
                taken = {**_taken_by_a_form(colours, row_values, without, found, metric, percent, {colour_evidence.ANOTHER_FILE}),
                         **_taken_by_a_form(colours, row_values, without, measured, metric, percent)}
                for k in colours.keys() - kept.keys():
                    # An open end of this number matters even if a rival moved further.
                    unbounded = next((e for e in measured.get(k, ()) if e.open_slow_end(metric)), None)
                    if unbounded:
                        source, effect, end, joint = k, unbounded, None, False
                    elif k in taken:
                        source, effect, end, joint = *taken[k], False
                    else:
                        source, effect, point = colour_evidence.loss_witness(k, row_values, measured, metric, percent)
                        end = point[source]
                        joint = sum(point[column] != v for column, v in row_values.items()) > 1
                    if unbounded or k in taken:
                        del colours[k]
                    own[k].append(colour_evidence.loss_note(column_name(k, judged), column_name(source, judged),
                                                            metric, precision, end, effect, joint, withheld=k in taken))
                if colours and where not in file_places:
                    doubts.update(personal)
                    for k, words in colour_evidence.pair_doubts(board, plat, task, compared, metric, effects, colours):
                        doubts.setdefault(k, []).append(words)
            if where not in file_places:
                note_colours = set(colours)
            marks.update(colours)
            green = [k for k in read if colours.get(k) == "best"]
            if any(_better(value[k], value[o], metric, CLEAR) for k, o in itertools.permutations(green, 2)):
                low, high = (f"{float(some(value[k] for k in green)):,g}" for some in (min, max))
                wide = wide or (WIDE, f"{WIDE}: {low} and {high} are both green, because numbers up to {float(percent):g} % apart count as about the same here")
        odd = _other_bits(judged, keys)
        for k, o in itertools.combinations(keys, 2):
            says, reasons = _known_of(plat, task, judged[k], judged[o], metric, digits)
            pairs[k, o] = pairs[o, k] = "numbers" if {k, o} & {*unlike, *estimate} else says      # no order was read from an estimate
            if says != "numbers":
                continue
            coloured = {k, o} & note_colours
            left, told, read = [], own[k] + own[o], board.read_from(plat, task, judged[k], judged[o], metric, digits)[:2]
            for w in reasons:
                if w == board.SAMPLER_COST:
                    continue  # the table explains the draw once
                if w in (judged[k][1].get("other_file"), judged[o][1].get("other_file")):
                    continue  # of two forms or files of one runtime the orders read one: the other one stands in the table, and nothing is amiss with it
                if told and (w.startswith(SAID_OF_ONE) or NOT_TIMED in w or any(whole.removeprefix("the ") in w for _, whole in told)):
                    continue        # _of_itself has said it, beside the number that it concerns
                whose = [x for x in (k, o) if x in odd] if _of_bits(w) else [
                    x for x, one, other in ((k, *read), (o, *read[::-1])) if _concerns(plat, task, one, other, w, metric)]
                few = "other bits" if _of_bits(w) else note_words(w)
                for x in whose if coloured else ():
                    if not any(few == words or w == whole for words, whole in own[x]):        # one without a colour too: the other one's colour stands on it
                        own[x].append((few, w))
                if not whose:
                    left.append(w)
            (of_row if coloured else others).update(list(dict.fromkeys(left)))
        notes.update({k: said for k, said in own.items() if said})
    most = max(of_row, key=of_row.get, default=None)        # the reason that most pairs share, the first where several do
    # Only the reason chosen for the row can stand in for a note beside a number.
    shared = most and note_words(most)
    for k, words_in_record in doubts.items():
        already = {few for few, _ in notes.get(k, ())}
        for words in words_in_record:
            few = note_words(words)
            if few == shared or few in already:
                continue
            if words.startswith("older version") and any(w.startswith("older version") for w in already):
                continue
            notes.setdefault(k, []).append((few, words))
            already.add(few)
    for k, words in forms.items():
        if k in judged:
            notes.setdefault(k, []).append((words, words))
    reasons = tuple(dict.fromkeys(note_words(w) for w, _ in (*of_row.most_common(), *others.most_common())))
    return RowMarks(marks, why, notes, most and (note_words(most), most), pairs, wide, uncompared, reasons)


def column_name(key, judged):
    return key if isinstance(key, str) and key != judged[key][0] else board.runtime_name(judged[key][0])


def table_note(rows, covered=None):
    """rows: {name of the row: its RowMarks}, one table -> (sentences, {name: a few words}). Where one reason for a whole row holds for more than half of the
    rows, one sentence names the exceptions. Keep a single row's own note. Explain each skipped comparison once.
    If given, covered collects the row names each sentence covers, by reason, so a shorter note can omit those names."""
    sentences = list(dict.fromkeys(itertools.chain(*(got.uncompared for got in rows.values()))))
    all_rows = rows
    rows = {name: got for name, got in rows.items() if not got.uncompared or "best" in got.marks.values()}
    said = {name: [pair[0] for pair in (got.note, got.wide, got.days) if pair] for name, got in rows.items()}
    for words in dict.fromkeys(itertools.chain(*said.values())):
        others = [name for name, got in rows.items() if words not in (*said[name], *got.reasons)]
        if len(rows) == 1 or len(others) * 2 >= len(rows):
            continue
        if covered is not None:
            covered.setdefault(words, set()).update(rows.keys() - set(others))
        if words == WIDE:
            what = f"green numbers of one row lie more than {CLEAR} % apart: {words}"
        elif words.startswith(("measured ", "not measured ", "timed ")):
            what = f"the numbers in this table were {words}"
        else:
            what = f"this holds for every row of this table: {words}"
        listed = " and ".join(filter(None, (", ".join(others[:-1]), *others[-1:])))
        sentences.append(f"Except for {listed}, {what}." if others else f"{what[0].upper()}{what[1:]}.")
        said = {name: [w for w in some if w != words] for name, some in said.items()}
    for name, got in all_rows.items():
        if got.files:
            said.setdefault(name, []).append(got.files[0])
    return " ".join(sentences), {name: "; ".join(some) for name, some in said.items() if some}


def _without_the_gain(plat, task, judged, keys, value, metric):
    """{key: its number without what LiteRT-LM may have gained from its repeated token (render_leaderboard.repeated_token_gain)}, for each number with such a gain."""
    gains = {k: 1 + Fraction(str(gain)) / 100 for k in keys if (gain := board.repeated_token_gain(plat, task, judged[k], metric))}
    return {k: value[k] / times if metric.endswith("_tps") else value[k] * times for k, times in gains.items()}


def _sure_colours(keys, value, without, metric, percent):
    """{key: "best" or None} where the green claim holds or fails for every possible repeated-token gain.
    A missing key can be green at one reading and ordinary at another. Each reading varies independently."""
    line, colours = 1 + percent / 100, {}
    fast, slow = ({k: 1 / v if metric.endswith("_tps") else v for k, v in some.items()} for some in ({k: value[k] for k in keys}, {k: without.get(k, value[k]) for k in keys}))
    edge = line * min(slow.values())        # at or below this time a number can be green
    for k in keys:
        if slow[k] <= line * min(fast[o] for o in keys if o != k):
            colours[k] = "best"
        elif fast[k] > edge:
            colours[k] = None
    return colours


def _taken_by_a_form(colours, values, without, measured, metric, percent, kinds=colour_evidence.BUILD_KINDS):
    """{green number: (column, evidence, its speed)}: the greens that one build, setting or form of another column, measured here, takes away by itself.
    The fastest such form is named."""
    taken = {}
    for k, effects in measured.items():
        for effect in effects:
            if effect.kind not in kinds:
                continue
            for end in dict.fromkeys((effect.low, effect.high)):
                if end == values[k]:
                    continue
                other = {**values, k: end}
                adjusted = {**without, k: without[k] * end / values[k]} if k in without else without
                sure = _sure_colours(other, other, adjusted, metric, percent)
                for green in colours.keys() - {k} - {key for key, rank in sure.items() if rank == "best"}:
                    if green not in taken or _better(end, taken[green][2], metric, 0):
                        taken[green] = k, effect, end
    return taken


def _better(one, other, metric, percent):
    """Is the first number better by more than so many %? Of two fractions, so that 105 is not more than 5 % above 100."""
    high, low = (one, other) if metric.endswith("_tps") else (other, one)
    return high * 100 > low * (100 + percent)


def painted(plat, task, one, metric, estimate=None):
    """The value that a number is coloured by, and so the one that a table prints large: the caller's estimate, else LiteRT-LM's prompt speed up to
    the first output token (prompt_clock.up_to_first_token), else the number its orders are read from, else the one on record; None = there is none."""
    if estimate is not None:
        return estimate
    if metric in one[1].get("average_step", {}):      # its sure end, which the page prints alone
        return one[1]["average_step"][metric]
    if metric == "prefill_tps" and one[1].get("prefill_printed"):
        return one[1]["prefill_printed"]
    value = board.ordered_number(plat, task, one, metric)
    return one[1]["prefill"] if value is None and metric == "prefill_tps" else value


def _wrong_itself(plat, task, one, metric):
    """Why a number is out of the colours of its row whatever stands beside it, "" = it is in: its reply is no language, empty or not about the question
    at all, it is known to be another number than the row says (render_leaderboard.known_wrong), or the file is for testing only."""
    if board._not_public(one[1]) == board.public_files.TEST_FILE:
        return board.public_files.TEST_FILE
    if metric == "prefill_tps" and one[1].get("prompt_clock_early_n"):
        return board.WRONG_CLOCK
    if wrong := board.known_wrong(plat, task, *one, metric):
        return wrong
    told = run_flags.reason_words(board.headline_reply(plat, task, one[1], "told"))
    return told if any(run_flags.SAID[c] in told for c in (run_flags.NO_PROMPT, run_flags.BROKEN, run_flags.OFF_TASK)) else ""


def _of_itself(plat, task, one, metric, estimated):
    """What a number that keeps its colour has to say of itself whatever stands beside it: [(a few words, the whole reason)]."""
    a, words = one[1], board._asked(plat, task, *one, metric).get("words", [])
    told = "" if a.get("every_reply") else run_flags.reason_words(board.headline_reply(plat, task, a, "told"))      # where every engine's reply is like that, the model does it
    said = "the reply repeats itself" if run_flags.SAID[run_flags.REPEATS] in told else next((s for s in run_flags.SAID.values() if s in told), told)
    out = [(board.NO_RELEASE, board.NO_RELEASE)] if board.release_mark(a) else []
    if told:
        out.append((said, told))
    out += [(f"older version {a['engine']}", f"older version: {a['engine']}")] if any(w.startswith("older version") for w in words) else []
    if a.get("ceiling_fell") or a["slowed"].get(metric):
        out.append(("slowed down by heat in this run", a["ceiling_fell"]) if a.get("ceiling_fell") else ("slowed down in this run", board.slowed_words(a, metric)))
    if why := board.average_step_note(a, metric):
        return out + [(ONE_STEP, why)]
    if metric == "ttft_ms" and (late := [w for w in a["ttft_words"] if w.startswith(prompt_clock.NO_START)]):
        return out + [("the clock started late, so the time may be longer", late[0])]
    untimed = [w for w in {"prefill_tps": a["prompt_words"], "ttft_ms": a["ttft_words"]}.get(metric) or [] if NOT_TIMED in w] + [UNTIMED] * estimated
    how = a.get("first_step") if metric == "prefill_tps" else ""
    if how == prompt_clock.ONE_CLOCK:
        untimed = []
    if how in (prompt_clock.AT_MOST, prompt_clock.SAME_FILE, prompt_clock.USUAL, prompt_clock.ONE_STEP):
        untimed = untimed or [UNTIMED]
    few = ONE_STEP if how == prompt_clock.ONE_STEP else OTHER_RUNS if a.get("prefill_open" if metric == "prefill_tps" else "ttft_open") else UNTIMED
    return out + [(few, w) for w in untimed[:1]]


def _of_bits(why):
    """Is this reason between two numbers that their files have different bits?"""
    return why.startswith(("the model files have different bits", "the model files are of two sizes")) or (
        why.startswith("the file of ") and " is heavier: a reply step reads " in why)


def _concerns(plat, task, one, other, why, metric):
    """Is this reason between two numbers about the first one alone: what held it back when it was timed (programs beside it, a setting or a release
    that is known to be slow), a fall in its own runs, its build, a file that nobody can download or an older one, an open question about it?"""
    a = one[1]
    if "beside the other side" in why:      # a difference between the two: the one with more beside it
        return (a["beside_mean"] or 0) >= (other[1]["beside_mean"] or 0)
    known = [*(w for w, *_ in board.held_back(plat, task, one, metric, other)), board.slowed_words(a, metric), board._disturbed(plat, *one), board.gpu_shared(plat, *one), board._build_lacks(plat, one, metric),
             board._out_of_reach(a), board._older(plat, *one), *board._asked(plat, task, *one, metric).get("words", [])]
    known += [w for w, so in (("the launches of one side are not one build", a["builds"] > 1), (BUILT_CACHE, a.get("cache_launches"))) if so]
    return any(w and why.startswith(w) for w in known)


def _other_bits(judged, keys):
    """The numbers whose files have other bits than those of more than half of the row; none where no bits are the row's own: then it concerns the row."""
    alike = {k: sum(o == k or board.bits_apart(judged[k][1], judged[o][1]) == [] for o in keys) for k in keys}
    most = max(alike.values(), default=0)
    return {k for k in keys if alike[k] < most} if most * 2 > len(keys) else set()


def _known_of(plat, task, one, other, metric, digits):
    """What the order function says of two numbers of a row -> ("order", []), ("same", []) or ("numbers", reasons). An order of two numbers that were timed in two states
    is "numbers", with the words that it carries: it stands, and no sentence or count of proven orders takes it."""
    got = board.order(plat, task, one, other, metric, digits)
    if got and (got[1] == board.SAME_BITS or board.rank_files(one[1], other[1])):
        reasons = [w for w in board.not_ranked(plat, task, one, other, metric, digits) if w.startswith(board.UNLIKE_STATES)]
        return ("numbers", reasons) if reasons else ("order", [])
    reasons = board.not_ranked(plat, task, one, other, metric, digits)
    if not got and board.about_the_same(plat, task, one, other, metric, digits) and not any(w.startswith(("the model file", "a model file", "an older export")) for w in reasons):
        return "same", []
    return "numbers", reasons or (["the model files have different bits"] if got else [board.undecided(plat, task, one, other, metric, digits)])


import render_leaderboard as board  # noqa: E402  (last: either of the two files can be the first one that is loaded)
