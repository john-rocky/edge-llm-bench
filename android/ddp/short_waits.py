"""Short waits for the tests of the lab client (run_ddp.py) and of ./bench cloud-week, in the test's own process or in one it starts.

Every list of waits of the modules is shortened, found by its form (a tuple of seconds under a name that ends in _S) and not by a list
kept here. A wait that is still long stops the test at once instead of being waited: LongWait names it."""
import contextlib
import time

LONGEST = 1.0           # seconds a test may really wait in one place
WAITS = (0.01, 0.02)    # what stands in for a list of waits


class LongWait(BaseException):
    """Not an Exception: the code under test takes those for a lost connection and tries again."""


def lists(*modules):
    """[(module, name)] of every list of waits in these modules."""
    return [(module, name) for module in modules for name, value in vars(module).items()
            if name.endswith("_S") and isinstance(value, tuple) and all(isinstance(x, (int, float)) for x in value)]


def shorten(*modules, waits=WAITS):
    """From here on -> a function that puts everything back."""
    before, real = [(module, name, getattr(module, name)) for module, name in lists(*modules)], time.sleep

    def sleep(seconds):
        if seconds > LONGEST:
            raise LongWait(f"a test would wait {seconds} s here; its waits are shortened in android/ddp/short_waits.py")
        real(seconds)

    def back():
        time.sleep = real
        for module, name, value in before:
            setattr(module, name, value)

    for module, name, _ in before:
        setattr(module, name, tuple(waits))
    time.sleep = sleep
    return back


@contextlib.contextmanager
def short(*modules, waits=WAITS):
    back = shorten(*modules, waits=waits)
    try:
        yield
    finally:
        back()
