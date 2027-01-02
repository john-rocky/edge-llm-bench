"""Work that several processes do at the same time. Each of them already holds everything that was read before."""
import os
import pickle
import sys
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool      # raised where a process dies: no record is missed in silence
from multiprocessing import get_context

MOST = 4        # processes
_work = ()


def _take(work):
    global _work
    _work = work


def _call(i):
    """The answer in bytes. Writing a deep record takes more levels than reading it did, and one record that is too deep must not stop all the others."""
    answer, levels = _work[i](), sys.getrecursionlimit()
    sys.setrecursionlimit(5 * levels)
    try: return pickle.dumps(answer, pickle.HIGHEST_PROTOCOL)
    finally: sys.setrecursionlimit(levels)


def cores():
    """One where a process cannot be forked safely: it would have to read everything again."""
    return min(MOST, len(os.sched_getaffinity(0))) if hasattr(os, 'sched_getaffinity') else 1


def together(work):
    """Yield what each call returns, in their order. A call may change nothing that is used after it: only its answer comes back."""
    count = min(cores(), len(work))
    if count < 2:
        for call in work: yield call()
        return
    with ProcessPoolExecutor(count, get_context('fork'), _take, (work,)) as pool:
        try: yield from map(pickle.loads, pool.map(_call, range(len(work))))
        except BaseException:
            pool.shutdown(cancel_futures=True)
            raise


def parts(items, size):
    return [items[i:i+size] for i in range(0, len(items), size)]
