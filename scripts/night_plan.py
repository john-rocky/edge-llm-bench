"""The commit that the firings after an evening step run on, one file for each phone in logs/dashboard-job.

The evening step sends a phone the builds and the model files that the weekly lists of its commit name, and nothing is sent later.
Lists of a newer commit can name a build that no phone has, and then they are skipped. So the evening step notes its commit here,
the firings up to the next evening step stay on it, and no post moves the checkout while one of them is still to come. What is
pushed in the meantime counts from the next evening step on."""
import datetime
import glob
import json
import os


def path(folder, key):
    return os.path.join(folder, f"night-plan-{key}.json")


def write(folder, key, commit, pins, firings, until, now=None):
    """Phone KEY was made ready on COMMIT. PINS: {"commit", "on_main_at"}, the newest change of the version pins here and when the
    checkout stood on origin/main with it, or the time of this evening step when it could not get there. FIRINGS: the naive local
    times of those to come. UNTIL: the next evening step."""
    now = now or datetime.datetime.now()
    os.makedirs(folder, exist_ok=True)
    note = {"key": key, "at": now.isoformat(timespec="seconds"), "until": until.isoformat(timespec="seconds"), "commit": commit,
            "pins": pins, "firings": [at.isoformat(timespec="seconds") for at in firings]}
    with open(path(folder, key) + ".part", "w", encoding="utf-8") as fh:
        json.dump(note, fh, indent=1)
    os.replace(path(folder, key) + ".part", path(folder, key))


def notes(folder, now=None):
    """The notes that hold now, the newest first; one that cannot be read is none."""
    now, out = now or datetime.datetime.now(), []
    for name in glob.glob(path(glob.escape(folder), "*")):
        try:
            with open(name, encoding="utf-8") as fh:
                note = json.load(fh)
            at, until = (datetime.datetime.fromisoformat(note[k]) for k in ("at", "until"))
            note["firings"] = [datetime.datetime.fromisoformat(t) for t in note["firings"]]
            if at <= now < until and note["key"] and note["commit"]:
                out.append((at, note))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return [note for _, note in sorted(out, key=lambda x: x[0], reverse=True)]


LATE = datetime.timedelta(minutes=3)        # launchd starts a firing some seconds after its minute, a busy computer later


def due(folder, now=None, but=None):
    """[(time, phone)]: the firings that are still to come before the next evening step; those of the phone BUT left out. One whose
    time is over by less than LATE may not have begun yet."""
    now = now or datetime.datetime.now()
    return sorted((at, note["key"]) for note in notes(folder, now) for at in note["firings"] if at > now - LATE and note["key"] != but)


def over(folder):
    """The checkout went on to a newer commit: whatever starts from now on is no firing that was prepared."""
    for name in glob.glob(path(glob.escape(folder), "*")):
        try:
            os.remove(name)
        except OSError:
            pass
