"""next/ and the benchmark whose records the tests read: this repository, or the checkout that BENCH_SOURCE names."""
import csv
import os
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parents[2]
PUBLIC = Path(os.environ.get('BENCH_SOURCE') or OUT)
sys.path[:0] = [str(OUT), str(PUBLIC / 'scripts')]
from next import read, read_lists
LISTS = Path(read_lists.__file__).resolve().parent / 'lists'
OF_THE_DAY = 'Set BENCH_SOURCE to a checkout whose results/summary/device-runs.csv contains 30,283 CSV rows including the header.'



def with_mac_firsts(book):
    """These lists, but the first reply of a Mac keeps its times after a start of the same program. The shared list can hold those back too."""
    book['withheld']['mac-first-order']['unless'] = dict(start_before='same')
    return book


def rows_of_the_day():
    """Whether the checkout holds the passes that the tests of all records count."""
    path = PUBLIC / 'results/summary/device-runs.csv'
    if not path.is_file():
        return False
    with path.open(newline='', encoding='utf-8') as stream:
        return sum(1 for _ in csv.reader(stream)) == 30283
