"""Output vocabulary. Raw runner spellings belong in the adapters."""
ID, SOURCE, SET, START, DAY, BEGAN = 'id source set start day began'.split()
MACHINE, UNIT, SYSTEM, PROCESSOR = 'machine unit system processor'.split()
MODEL, TASK, RUNTIME, PROGRAM, RELEASE, ORDER = 'model task runtime program release order'.split()
FILE, CONDITIONS, SETTINGS, PASSES = 'file conditions settings passes'.split()
BROKEN, NOTES, PURPOSE = 'broken notes purpose'.split()
NAME, MARK, BYTES, PUBLIC, BITS = 'name mark bytes public bits'.split()
DRAFT, CONTEXT, USUAL, UNKNOWN = 'draft', 'context', 'usual', 'not said'
N, ROLE, COUNTS, WHY, PROMPT, REPLY, VALUES = 'n role counts why prompt_tokens reply_tokens values'.split()
V, HOW, TIMED, ESTIMATE = 'v how timed estimate'.split()
FIRST, LATER, STARTUP = 'first', 'later', 'after start-up'
PREFILL, DECODE, TTFT, TOTAL, MEMORY, STEADY = 'prefill_tps decode_tps ttft_ms total_ms memory_mb memory_steady_mb'.split()
CELL, COMPARISON, TRIAL = 'cell comparison trial'.split()
RECORD, WENT, TO = 'record went to'.split()
CONTENT = '_content'        # what a file says, until it is known whether a launch comes of it
UNUSABLE = '_unusable'      # the measures that a pass names without a number that can be used: a word, zero, less than zero
NUMBER, LEFT, UNREADABLE, DUPLICATE = 'number left-out unreadable duplicate'.split()
REQUIRED = MACHINE, PROCESSOR, MODEL, TASK, RUNTIME, FILE, DAY
MISSING = 'The record does not say its {}'
WARMUP = 'The runner recorded this warm-up separately.'
SHORT_REPLY = 32        # tokens; the speed of a shorter reply says nothing
KEPT_BESIDE = 'kept beside its set, not counted in it'       # a record in a folder beside/ of its set: for the watch alone
DIAGNOSTIC = 'This is a diagnostic run.'
KNOWN_AS = 'known_as'
# What a first reply of a Mac says of the starts before it.
AFTER_ITS_OWN = "right after another start of the same program"
NOT_OPENED_THAT_DAY = ("On this Mac, each first reply comes right after an uncounted start of the same program with the same file. "
                       "It is not the wait of someone who opens the program for the first time that day.")
FIRST_ON_A_MAC = "on a Mac this also depends on which programs ran before it"
JUST_BEFORE = "other programs ran just before it"
