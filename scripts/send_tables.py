#!/usr/bin/env python3
"""Send the comparison tables that another computer counted.

  python3 scripts/send_tables.py DIR COMMIT [--dry-run]

DIR holds the tables under their own paths, as scripts/renew_lines.py left them in a checkout of main at COMMIT. They go onto main as
one commit (the addresses of new model files as one more) when the switches renew_lines and push_bench are on, and only while main
still has the tables that they were counted from. The records and the checkout stay as they are.

Exit 1 when one of the commits was not sent: the line on stderr says which and why.
"""
import argparse
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dashboard_post as post
import switches

ROOT = post.ROOT


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", metavar="DIR")
    ap.add_argument("commit", metavar="COMMIT")
    ap.add_argument("--dry-run", action="store_true", help="compare them with main's and send nothing")
    args = ap.parse_args(argv)
    path = os.path.join(ROOT, post.SWITCH_REL)
    lock, holder = post.take_lock(ROOT, 900)
    if lock is None:
        print(f"send_tables: another post still holds the checkout (pid {holder})", file=sys.stderr)
        return 1
    try:
        with lock, tempfile.TemporaryDirectory() as tmp:
            sw = post.load_switch(path)     # now that it is this program's turn: a switch can have moved while it waited
            if args.dry_run or not switches.read(path).values["renew_lines"]:
                sw = dict(sw, push_bench=False)
            said = post.post_lines(ROOT, sw, tmp, (args.commit, os.path.realpath(args.folder)))
    except (OSError, RuntimeError) as e:
        print(f"send_tables: {e}", file=sys.stderr)
        return 1
    print(said or "Main has these tables.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
