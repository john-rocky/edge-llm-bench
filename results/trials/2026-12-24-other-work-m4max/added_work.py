"""One process of the added work: python3 added_work.py SECONDS copies|computes. A line "1" on its standard input starts the work, "0" stops it."""
import select
import sys
import time

end, on, x, copies = time.monotonic() + float(sys.argv[1]), False, 1, sys.argv[2] == "copies"
a, b = (bytearray(32 << 20), bytearray(32 << 20)) if copies else (None, None)
while time.monotonic() < end:
    if on:
        stop = time.monotonic() + 0.002
        while time.monotonic() < stop:
            if copies:
                b[:] = a
            else:
                x = x * 1103515245 % 2147483648
    if select.select([sys.stdin], [], [], 0 if on else 1.0)[0]:
        line = sys.stdin.readline()
        if not line:
            break
        on = line.strip() == "1"
