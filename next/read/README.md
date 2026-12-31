# Reading the records

`next/read` turns the records of a folder into launches and says of every record where it went. It is the only place
that knows the names and the forms of older records; what comes after it knows none. Python 3.9 or later, nothing else. The command below ends with the launches. The Python lines go on to the chosen numbers.

```sh
python3 -B -m next.read results/raw --out launches.jsonl --inputs records.json
```

```python
from next import read, read_lists
from next.choose import choose

lists = read_lists.read()
launches, records = read.read("results/raw", lists)
view, pairs, where = choose(launches, lists)
inputs = read.went(records, where)      # every record: the numbers it is in, or why it is in none
```

| file | what it does |
|---|---|
| `records.py` | finds the files of records and opens them |
| `new.py` | a record in the new form (it has `form`) |
| `summary.py`, `measure.py` | read passes from older records using the timing and selection rules in `scripts/` |
| `identity.py`, `tables.py` | which file ran: by its digest, by the lists, by `history.json` for older revisions |
| `group.py` | where a start begins and which passes count |
| `asides.py`, `way.py` | what has to be said beside a number, and how it was measured |
| `known.tsv` | every field that an older record may have, and whether it is read, kept as a detail or passed over |

The scripts lie beside `next/`. A copy of `next/` alone finds them through `BENCH_SOURCE`, the path of a checkout.
