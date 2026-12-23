#!/usr/bin/env python3
"""The other half of the cases of scripts/release_road_selftest.py: a CI job of its own."""
import sys

import release_road_selftest

if __name__ == "__main__":
    sys.exit(release_road_selftest.main(1))
