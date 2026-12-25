"""What a new record still needs from a person. The jobs store records at any hour, and some of them need a line that only a person can write: where a
new model file can be fetched, or why two numbers have no order. The checks of this repository warn about such a gap for DAYS days and fail after them."""
import datetime
import os

DAYS = 3


def overdue(gaps, today=None):
    """gaps: [(day of the newest record behind it, YYYY-MM-DD, and what is missing, in words)] -> the words of those older than DAYS. The others are printed."""
    today, late = today or datetime.date.today(), []
    for day, words in gaps:
        if (today - datetime.date.fromisoformat(day)).days > DAYS:
            late.append(words)
        elif os.environ.get("GITHUB_ACTIONS"):
            print(f"::warning title=A new record needs a person::{' '.join(words.split())}")
        else:
            print(f"needs a person until {datetime.date.fromisoformat(day) + datetime.timedelta(DAYS)}: {words}")
    return late
