"""Every cell of the table worked out again. It never reads the program that chose the numbers."""
from pathlib import Path
import sys

if __name__ == "check":     # the tests import it from the folder next/
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
