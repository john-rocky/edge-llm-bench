"""Give the public table functions the current records, even for indirect lookups."""
from contextlib import contextmanager
from functools import lru_cache, wraps
from pathlib import Path
from threading import RLock

import gc
import os
import bench_common
import build_summary
import render_leaderboard as board

_lock = RLock()


@lru_cache(maxsize=64)
def _head(root):
    """Return the prefix used by the legacy scripts for paths relative to their checkout."""
    try:
        way = os.path.relpath(root, build_summary.ROOT)
    except ValueError:          # two drives of a Windows machine
        return ''
    return '' if way == '.' else Path(way).as_posix() + '/'


def below(root, source):
    """The path of a record as the reader has it: below the folder that is read, whichever way led to that folder."""
    path, root = Path(source), Path(root)
    if path.is_absolute():
        return (path if path.is_relative_to(root) else path.resolve()).relative_to(root if path.is_relative_to(root) else root.resolve()).as_posix()
    name, head = path.as_posix(), _head(root)
    return name.removeprefix(head if head and name.startswith(head) else 'results/raw/')


class _LogHeader:
    """Use a literal to locate candidate lines, then run the original regex."""
    def __init__(self, pattern, literal):
        self.pattern = pattern
        self.literal = literal

    def __getattr__(self, name):
        return getattr(self.pattern, name)

    def finditer(self, text):
        start = 0
        while (position := text.find(self.literal, start)) >= 0:
            beginning = text.rfind('\n', 0, position) + 1
            found = self.pattern.match(text, beginning)
            if found:
                yield found
            end = text.find('\n', position)
            if end < 0:
                return
            start = end + 1

    def search(self, text):
        return next(self.finditer(text), None)


@contextmanager
def reading():
    """Share pure console and reply checks for the duration of one read."""
    import parsers
    import stored_reply
    import cpu_library
    import fastest_forms
    from .. import measurements
    from . import elapsed, measure, wrong
    with _lock:
        # The ledger and launches live until the end of the read. Repeatedly
        # tracing them as old garbage costs a full walk of a growing raw tree.
        # Keep minor collections and the caller's GC enabled/disabled state.
        thresholds = gc.get_threshold()
        saved = {}
        try:
            gc.set_threshold(max(10000, thresholds[0]), 100, 100)
            for module, name, size in (
                (parsers, 'cut_aggregated', 8),
                (parsers, '_work_window', 8),
                (cpu_library, 'of_log', 8),
                (stored_reply, 'one_word', 4096),
                (board, '_release_numbers', 1024),
                # What a name says, asked for every row of every set.
                (board, 'engine_of', 1024),
                (board, 'place', 1024),
                (board, 'form_model', 1024),
                (board, '_one_model', 1024),
                (board, '_repairs_named', 4096),
                (fastest_forms, 'one_model', 1024),
                (fastest_forms, 'engine', 1024),
                (wrong, 'at_path', 8192),
                (measure, 'amount_field', 512),
                (measurements, 'fraction', 4096),
                (fastest_forms, 'lines_at', 256),   # or the table's file is looked at for every number
                (elapsed, 'consoles', 8),           # the records of one launch share its log
            ):
                fn = saved[module, name] = getattr(module, name)
                setattr(module, name, lru_cache(size)(fn))
            for name, literal in (('RE_BENCHMARK_INFO', 'BenchmarkInfo:'),
                                  ('RE_AGGREGATED_BENCHMARK_INFO', 'Aggregated BenchmarkInfo')):
                pattern = saved[parsers, name] = getattr(parsers, name)
                setattr(parsers, name, _LogHeader(pattern, literal))
            window = parsers._work_window
            def with_load(text):
                if 'Init Total:' in text or 'ORTGENAI ' in text or ' executorch:' in text:
                    return window(text)
                return None, None
            parsers._work_window = with_load
            yield
        finally:
            for (module, name), fn in saved.items():
                setattr(module, name, fn)
            gc.set_threshold(*thresholds)


class Rows(list):
    """CSV dictionaries, shared between the two annotations of this batch."""


def below_root(func, root):
    """Temporarily use root as the legacy leaderboard's checkout when resolving record paths."""
    @wraps(func)
    def ask(*args):
        own, board.ROOT = board.ROOT, str(root)
        try: return func(*args)
        finally: board.ROOT = own
    return ask


@contextmanager
def local_tables(rows, raw=None, root=None):
    # The public module keeps process-wide indices. Install fresh lazy indices
    # for this read and restore the caller's (including any cached data).
    # root: a folder of records that is not the program's own; the log of a reply lies there, beside its record.
    with _lock:
        names = ('_first_steps', '_cooled_lists', '_launches_of_sets', '_first_runs', '_last_runs', '_revisions',
                 '_whole_reply', '_reply_starts', '_loops', '_second_clock', '_left_over', '_start_temperatures')
        saved = {k: getattr(board, k) for k in (*names, 'load', 'arm_row', '_raw_file')}
        cells = lru_cache(None)(lambda: bench_common.in_cells(rows))
        arms = {}
        ids = {id(r) for r in rows}

        def arm(group, include_cpu_capped=False, later=False, first=False):
            # A sitting and a physical start sometimes have exactly the same
            # passes. The cap switch matters only for capped runs.
            if later or first or any(id(r) not in ids for r in group):
                if later or first:
                    return saved['arm_row'](group, include_cpu_capped, later, first)
                return saved['arm_row'](group, include_cpu_capped=include_cpu_capped)
            key = (tuple(map(id, group)), include_cpu_capped and
                   any(r.get('cpu_capped') == 'true' for r in group))
            if key not in arms:
                arms[key] = saved['arm_row'](group, include_cpu_capped=include_cpu_capped)
            return arms[key]

        try:
            board.load = lambda name: cells() if name == 'device-runs.csv' else []
            for k in names:
                fn = saved[k]
                if hasattr(fn, '__wrapped__'):
                    setattr(board, k, lru_cache(None)(below_root(fn.__wrapped__, root) if root and k == '_whole_reply' else fn.__wrapped__))
            if raw is not None:
                board._raw_file = raw.get
            board.arm_row = arm
            yield
        finally:
            for k, fn in saved.items():
                setattr(board, k, fn)


def standalone(func):
    """The modules also accept an independent stream of device rows."""
    @wraps(func)
    def annotate(root, rows):
        if isinstance(rows, Rows):
            return func(root, rows)
        rows = list(rows)
        with local_tables(rows):
            return func(root, rows)
    return annotate
