"""Has the page put a set of this computer off until a second evening? Then its rows are measured again.

The page can hold a new set back because a speed is far from its last one (door.py), and waits.json beside the page says what each set waits for.
Before it measures, night.py --send asks here. A set that waits for a second evening, whose sitting is in the folder of results and was measured on
an earlier evening than this one, moves from there to the folder "aside" next to it. A row that is not measured is among the first of a night, so
the second evening comes by itself. So does a set that was left to a person only because no second evening had come: a computer that measures once a
week is that late. After a month the page would not lay the two side by side, and the set stays with its person. Nothing is deleted, and the
records that were sent stay where they are.

A nightly comparison of two releases stays too: the next nights repeat it by themselves, and they read from its sittings how far it is.

Nothing moves when the clone sends to no repository of GitHub, when there is no such list, when it cannot be read or is older than two days, and
while another measurement uses the folder. The night then goes on as without this file.
"""
from contextlib import ExitStack
from datetime import date, datetime, timedelta, timezone
import http.client
import json
from pathlib import Path
import re
import sys
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import door
import waits

RAW = "results/raw/"
OLD = timedelta(days=2)     # GitHub builds the page at least once a day
REMOTE = re.compile(r"(?:(?:https?|ssh|git)://)?(?:[^/@]+@)?(?:www\.|ssh\.)?github\.com(?::\d+/|[:/])/?([\w-]+)/([\w.-]+?)(?:\.git)?/?", re.I)


def address(remote):
    """Where GitHub Pages shows the page of this repository. A domain of its own is reached from there."""
    found = REMOTE.fullmatch(remote.strip())
    if not found:
        return None
    owner, name = found[1].lower(), found[2]
    return f"https://{owner}.github.io/" + ("" if name.lower() == f"{owner}.github.io" else f"{name}/")


def asked(page, now):
    """(the entries that wait for a second evening, what is wrong with the list)"""
    try:
        with urllib.request.urlopen(f"{page}{door.NAME}?at={now.timestamp():.0f}", timeout=30) as answer:
            data = answer.read()
    except urllib.error.HTTPError as error:
        return [], None if error.code == 404 else f"{door.NAME} of the page gives {error.code}"
    except (OSError, http.client.HTTPException):
        return [], f"{door.NAME} of the page does not answer"
    found = door.before(data)
    if not found:
        return [], f"{door.NAME} of the page is damaged"
    entries = [entry for entry in found["waits"] if entry["kind"] == "far" and (entry["needs"] == door.SECOND or entry["needs"] == door.PERSON and entry["why"].endswith(door.ALONE))]
    tomorrow = now.astimezone(timezone.utc).date() + timedelta(days=1)      # the page with this night on it
    entries = [entry for entry in entries if (tomorrow - date.fromisoformat(entry["since"])).days <= door.MONTH]
    try:
        if entries and now - datetime.fromisoformat(found["made"].replace("Z", "+00:00")) > OLD:
            return [], f"{door.NAME} of the page is older than two days"
    except (AttributeError, KeyError, TypeError, ValueError):
        return [], f"{door.NAME} of the page does not say when it was made"
    return entries, None


def put_aside(git, remote, tip, results, now):
    """Move them, and say it in a line for each. git = night.git, tip = the newest commit of the repository that the clone sends to."""
    page = address(git("remote", "get-url", remote))
    if not page:
        return [f"{remote} is not at github.com, so no page is asked which sets wait for a second evening"]
    entries, wrong = asked(page, now)
    if wrong:
        return [f"{wrong}. Nothing is put aside"]
    ours = [folder for entry in entries if (folder := here(git, tip, results, entry, waits.evening(dict(start=now.isoformat()))))]
    if not ours:
        return []
    import week
    said = []
    with ExitStack() as stack:
        try:
            week.lock(stack, results / "orders/lock")
        except (OSError, ValueError, week.Busy) as error:
            return [f"Nothing is put aside: {error}"]
        for folder in ours:
            there = results.with_name("aside") / folder.name
            if there.exists() or there.is_symlink():
                said.append(f"{folder.name} stays, because {there} is there already")
                continue
            there.parent.mkdir(exist_ok=True)
            folder.rename(there)
            said.append(f"{folder.name} is measured again, because the page waits for a second evening. It lies in {there.parent} now")
    return said


def here(git, tip, results, entry, tonight):
    """The folder of this set, if it is one of ours and of an earlier evening. Two computers can give a sitting one name, so the plan has to be the one that was sent."""
    folder = results / entry.get("sitting", "")
    if not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z._-]*", folder.name) or folder.parent != results or folder.is_symlink() or not (folder / "plan.json").is_file():
        return None
    if "/" in entry["set"] or git("rev-parse", "--verify", "-q", f"{tip}:{RAW}{entry['set']}/plan.json", ok=(0, 1, 128)) != git("hash-object", "--stdin", data=(folder / "plan.json").read_bytes()):
        return None
    week = json.loads((folder / "plan.json").read_bytes()).get("week")      # a set that somebody measured by hand has none, and no night would repeat it
    try:
        causes = [json.loads(path.read_bytes())["cause"] for path in (results / "orders").glob(f"*-{week}.json")] if week else []
        if not causes or any("row" in cause and cause["old"] for cause in causes):      # a row of the nightly list and the release before it
            return None
    except (KeyError, TypeError, ValueError):      # a damaged order holds back its own sitting alone
        return None
    return folder if "" < door.Set(folder).evening < tonight else None
