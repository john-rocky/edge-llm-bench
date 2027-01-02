# How the plan tracks measurement sessions and retries

- A sitting is one measurement session stored in its own folder. A timestamp without an offset means UTC. For each group `done` wins, then `busy`, `given-up` and `owed`. Within one state the latest sitting wins, and for equal instants the last folder in path order. With no matching sitting, `by` is null.
- Wanted number names form a set. IDs and requested replies must be nonblank text. Pass `n` must be a positive integer.
- A sitting in which only other programs stood in the way (`crowded` launches, and no launch short for another reason) uses up no try. The night has its own limit of sittings.
- A program that says it cannot load the model (`cannot_load`) ends every launch of that file with that release in the run. The row is no gap of its group, unless two releases of the program are compared. Nights ask again with its next release.
- The first closing wins. A readable final event needs no trailing newline. Whitespace-only event lines are empty.
- Record paths must resolve inside the sitting. A `.json` file holds one launch object and a `.jsonl` file holds one per line. Aliases of the same path count once.
- Numbering starts over in each record. If two matching, unbroken records claim the same counted position, neither gets that position. Other positions are judged separately.
- A partly reached row is short if any launch began without an end or had an `ended` event. Otherwise an omission takes precedence over an unreached launch. If only the base failed, the first incomplete row in base order explains the group.
- When a launch falls short without a more specific reason, use its end word, `missing passes` for `ok`, or `no end` for an interrupted launch. A permanent omission supplies the stop reason when the same sitting also exhausts the tries.

## Shell interface

The shell prints one JSON value. Bad calls exit 2. Data errors returned by the plan functions have an `error` field and exit 0. A dash reads a JSON object from standard input. `python3 next/run.py --plan-only` with the options of a run prints a plan, for `plan.json` and for `WANTED.json`. `DIR` is the folder of one sitting, new or empty for `make`. `a1` and `b1` stand for launch ids of its plan. Square brackets mark what may be left out.

```sh
python3 -B -m next.plan make DIR - < plan.json
python3 -B -m next.plan began DIR '{"launch":"a1"}'
python3 -B -m next.plan ended DIR '{"launch":"a1","exit":0,"how":"ok","records":["0001.json"]}'
python3 -B -m next.plan left-out DIR '{"launch":"b1","code":"no-file","why":"The file is missing.","never":false}'
python3 -B -m next.plan closed DIR '{"how":"done"}'
python3 -B -m next.plan state DIR
python3 -B -m next.plan owed WANTED.json [--tries N] DIR...
python3 -B -m next.plan again WANTED.json [--tries N] [--cannot ROW]... DIR...
```
