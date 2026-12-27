#!/usr/bin/env python3
"""The hours in which this computer puts nothing onto main by itself: no_push in ops/local-paths.json, a list of
"Sunday 10:00-12:00" (every week) or ["YYYY-MM-DD HH:MM", "YYYY-MM-DD HH:MM"] (once).

A change that is prepared for such an hour is checked on the main of that moment, and a commit that comes in between makes
the checks run again. So scripts/release_road.py lands nothing then, and scripts/dashboard_job.py leaves its posts for the
next firing.
"""
import datetime
import re

DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")      # whatever this computer's language


def read(doc):
    """[(weekday or None, begins, ends)] of ops/local-paths.json as read. ValueError, in words, when no_push is no such list."""
    out = []
    try:
        for hours in doc.get("no_push", []):
            week = re.fullmatch(rf"({'|'.join(DAYS)}) (\d\d:\d\d)-(\d\d:\d\d)", hours) if isinstance(hours, str) else None
            begins, ends = (datetime.datetime.strptime(at, "%H:%M" if week else "%Y-%m-%d %H:%M") for at in (week.groups()[1:] if week else hours))
            if begins >= ends:
                raise ValueError
            out.append((week and DAYS.index(week[1]), begins, ends))
    except (TypeError, ValueError):
        raise ValueError('no_push in ops/local-paths.json is no list of "Sunday 10:00-12:00" or ["YYYY-MM-DD HH:MM", "YYYY-MM-DD HH:MM"], '
                         "the first before the second") from None
    return out


def held(hours, now):
    """(begins, ends) of the hours that hold NOW, or None."""
    for day, begins, ends in hours:
        if day is not None:         # every week on that day
            if now.weekday() != day:
                continue
            begins, ends = (datetime.datetime.combine(now.date(), at.time()) for at in (begins, ends))
        if begins <= now < ends:
            return begins, ends
    return None
