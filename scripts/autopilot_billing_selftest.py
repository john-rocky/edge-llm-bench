#!/usr/bin/env python3
"""The billing cases of scripts/autopilot_selftest.py."""
import sys

import autopilot_selftest

if __name__ == "__main__":
    sys.exit(autopilot_selftest.main(["billing", *sys.argv[1:]]))
