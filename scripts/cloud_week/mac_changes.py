"""What a look on this Mac found, from the warm runs of the launches the pair admitted."""

import csv

import changed
import first_look
import mac_beside
import this_mac

WORDS = ("faster", "slower", "unchanged", "no answer")
SPEEDS = ("decode", "prefill")


def speeds(folder, pair):
    """The new launches share a capture. Use the ids in the pair to count each run just once."""
    files = {leg["file"] for leg in pair["launches"]}
    rows = {r["id"]: r for file in files for r in mac_beside.records(folder / file)}
    sides = {"old": [], "new": []}
    for leg in pair["launches"]:
        sides[leg["side"]].extend(rows[key]["metrics"] for key in leg["ids"] if not rows[key]["metrics"].get("coldRun"))
    out = {}
    for speed in SPEEDS:
        key = mac_beside.NUMBERS[speed]
        both = first_look.both({side: [r[key] for r in runs if r.get(key)] for side, runs in sides.items()})
        if all(both):
            out[speed] = both
    return out


def measured(sessions):
    """One entry per row even after a cut and a return. A pair without an answer also has a place here."""
    out = {}
    for folder, doc in sessions:
        pairs = {p["slug"]: p for p in mac_beside.read_json(folder / "beside_pairs.json", {}).get("pairs", []) if p["counts"]}
        for job in doc["jobs"]:
            row = job["rows"][0]
            if job["state"] == "skipped" or out.get(row, {}).get("speeds"):
                continue
            result = out[row] = {"start": doc["started"], "device": doc["mac"]["model"], "name": job["name"],
                                 "speeds": {}, "reason": doc["problem"] or job["reason"]}
            if doc["admitted"] and job["state"] == "complete":
                pair = pairs.get(job["launches"][0]["slug"])
                if pair:
                    result["speeds"] = speeds(folder, pair)
                    result["pin"] = pair["pinned"]
    return out


def judge(row, now, earlier):
    """One configuration may move in two speeds. Show both and make no single call if they go opposite ways."""
    _, runtime, _, task, *_ = row.split()
    backend = this_mac.options(row).get("backend", "gpu")
    processor = changed.processor("mac", f"{runtime}-{backend}")
    history = [one for one in (earlier, now) if one and one["device"] == now["device"] and one.get("pin") == now.get("pin")]
    signs, moving, details = set(), False, []
    for speed, sides in now["speeds"].items():
        measurements = [(one["start"], *one["speeds"][speed]) for one in history if speed in one["speeds"]]
        where = now["device"], processor, changed.runtime(runtime), task, speed
        verdict = changed.verdict(measurements, "mac", where)
        sign = verdict["sign"]
        moved = first_look.moved_apart(*sides)
        if sign or moved:
            moving = True
            signs.add(sign)
        elif verdict["word"] is None:
            signs.add(0)
        old, new = (one["median"] for one in sides)
        change = changed.percent(*sides)
        details.append((speed, old, new, change, sign, moved))
    word = ("no answer" if not details else "faster" if signs == {1} else "slower" if signs == {-1}
            else "no answer" if signs else "unchanged")
    return word, moving, details


def report(runtime, tag, night, now, earlier, folder):
    """The text and table of this night, and exactly the rows to take again."""
    counts = dict.fromkeys(WORDS, 0)
    lines, again = [], []
    with (folder / "look.tsv").open("w", newline="") as stream:
        table = csv.writer(stream, delimiter="\t", lineterminator="\n")
        table.writerow(["row", "answer", "speed", "old", "new", "percent", "reason"])
        for row, result in now.items():
            word, moving, details = judge(row, result, earlier.get(row))
            counts[word] += 1
            if night == 1 and (moving or not details):
                again.append(row)
            if not details:
                table.writerow([row, word, "", "", "", "", result["reason"]])
            shown = []
            for speed, old, new, change, sign, moved in details:
                table.writerow([row, word, speed, old, new, change, ""])
                if sign or moved:
                    shown.append(f"{speed} {old:g} to {new:g} tok/s ({change:+.1f} %)")
            if shown:
                backend = this_mac.options(row).get("backend", "gpu").upper()
                lines.append(f"{result['name']}, {row.split()[3]}, {backend}, {word}: {', '.join(shown)}.")
    what = f"{mac_beside.LABEL[runtime]} {tag} on this Mac, night {night}"
    summary = ", ".join(f"{n} {word}" for word, n in counts.items())
    if again:
        how_many, = this_mac.count(len(again), "configuration", "configurations")
        lines.append(f"A second night will check {how_many} at least 12 hours later.")
    return "\n".join([f"{what}: {summary}.", *lines]), again
