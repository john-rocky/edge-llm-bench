"""Use the same commands as compare_launches.py, with this file in its place.

Run the whole input through each reader. Compare the surviving launches and
choose again from just those launches on both sides. Check the real publication
with all omissions included too. Pass --build to run the page program as well.
"""
import argparse
import inspect
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))
from next import read, read_lists
from next.check import table
from next.choose import choose
from next.tests.test_read import modern, record

AT = "2027-01-01T00:00:00Z"
DAY = "2026-12-30T"
EVENING = DAY + "18:00:00Z"
SAMPLE = Path("results/raw/2026-12-31-dashboard-v1-winpc-repeat-windows") / (
    "litert-lm-cpu_litert-community_Qwen3-0.6B_native-benchmark-1024x256__warm__package.jsonl")
LIMITS = json.loads((Path(__file__).resolve().parents[1] / "lists/launch_limits.json").read_text())


def cases(form):
    def row(t, side="a", speed=10, machine="desk", group="day"):
        if form == "new":
            d = modern(start=t, set=group, machine=machine, runtime=side, program=side)
            d["file"]["name"] = "one"
            d["passes"][0].update(reply_tokens=41)
            d["passes"][0]["values"]["decode_tps"]["v"] = speed
        else:
            d = record(timestamp=t, runtime=side)
            d["device"]["modelIdentifier"] = machine
            d["metrics"]["decodeTokensPerSecond"] = speed
        return group, d

    def series(*times):
        return [row(t) for t in times]

    if form == "old":
        for i in (0, 1):
            for failed in (False, True):
                with SAMPLE.open() as f:
                    d = json.loads(next(f))
                d["conditions"]["launchPasses"][i]["decodeTokensPerSecond"] = 1000001
                if failed:
                    d["conditions"]["protocolFlags"] = ["reply-broken"]
                yield f"sample31-{i}-{failed}", [("day", d)], AT, [] if failed else [1-i]

    for label, first, last in (
            ("mixedturn", "18:00:00+09:00", "18:03:00"),
            ("earlyturn", "09:00:00Z", "09:03:00"),
            ("turn", "09:00:00Z", "09:03:00Z"),
            ("different-offsets", "18:00:00+09:00", "18:03:00+09:00"),
            ("late", "09:00:00Z", "09:03:00Z")):
        rows = [row(DAY + t, side) for side, t in zip("abba", (first, "09:01:00Z", "09:02:00Z", last))]
        if label == "late":
            rows[3] = row("2031-12-30T09:03:00Z")
        rows.append(row(DAY + "19:00:00Z", speed=40, group="other"))
        yield label, rows, AT, [3] if label == "late" else []
    dated = "2027-01-01-sample"
    yield "dateline", [row("2026-12-31T12:15:00-11:00", group=dated),
                        row("2027-01-01T13:30:00", machine="laptop", group=dated)], AT, []
    yield "noon", series(DAY + "11:59:00", DAY + "12:01:00+09:00"), AT, []
    yield "midnight", series("1970-01-01T00:00:00Z", "2026-12-31T00:00:00+09:00"), AT, [0]
    yield "unzoned", series("1970-01-01T00:00:00Z", DAY + "18:03:00"), AT, [0]
    for t in ("20261230", "2026-W53", "2026-12-30", "2026-12-30Z",
                           "2026W533", "2026-W53-3", "20261230Z", "2026-12-30z",
                           "19700101", "1970-W01", "2027-01-05", "20270105", "2027-01-05Z",
                           "2027-01-03T02:00:00", "2027-01-02T14:00:00.000001",
                           "9999-12-31T23:59:59-08:00", "2020-W01-1T15:00:00Z",
                           "0001-01-01T00:00:00+14:00"):
        for mixed in (False, True):
            other = [EVENING] if mixed else []
            yield f"date-{t}-{mixed}", series(t, *other), AT, [] if t.startswith("2026") else [0]
    for end in ("19:00:00z", "19:00:00.1z", "19:00:00Z", "19:00:00.1+0000"):
        yield end, series(EVENING, DAY+"18:01:00Z", DAY+"18:02:00Z", DAY+end), AT, []
    times = (EVENING, DAY+"18:01:00Z", DAY+"18:02:00Z")
    yield "past", series(*times), "2026-12-29T00:00:00Z", [0, 1, 2]
    yield "twoweeks", series(*times, "2020-W01-1T13:00:00Z"), AT, [3]
    yield "cross", series(*times, "2026-W53-4T13:00:00Z"), AT, []
    yield "fallback", [row("1970-01-01", group="2026-W53-3-example")], AT, [0]
    yield "distant", series("9999-01-02T00:00:00Z", "9999-01-02T00:00:00.000001Z"), "9999-01-01T00:00:00Z", [1]
    yield "boundary", series("2020-01-01T00:00:00+14:00", "2027-01-02T00:00:00Z",
                             "2027-01-02T14:00:00", "2027-01-02T00:00:00.000001Z"), AT, [3]
    reasons = [LIMITS["start"]["early"], LIMITS["start"]["late"], LIMITS["overflow"]]
    reasons.extend(x["why"] for x in LIMITS["measures"].values())
    for i, why in enumerate(reasons):
        rows = series(*times, DAY+"18:03:00Z")
        rows[-1][1].update(broken=why, known={"broken":"list"})
        yield f"runner-{i}", rows, AT, [3]
    if form == "old":
        rows = series(*times, DAY+"18:03:00Z")
        metrics = rows[-1][1]["metrics"]
        del metrics["firstTokenLatencyMS"]
        metrics["ttft_s"] = 1e308
        yield "overflow", rows, AT, [3]
    for i, (prompt, reply, first) in enumerate(((2500000,125000,0.05), (20000000,1000000,0.01),
                                               (500000,625000,0), (20000001,20,1), (80,1000001,1), (80,20,0.009))):
        rows = series(EVENING, DAY+"18:01:00Z")
        d = rows[1][1]
        if form == "old":
            d["metrics"].update(promptTokensPerSecond=prompt, decodeTokensPerSecond=reply, firstTokenLatencyMS=first)
        else:
            d["passes"][0]["values"] = {k:dict(v=v, how="timed") for k,v in zip(
                ("prefill_tps", "decode_tps", "ttft_ms"), (prompt, reply, first))}
        yield f"rates-{i}", rows, AT, [1] if i >= 3 else []


def compare(root, lists, at, excluded, save):
    # Readers before the limits have no build time.
    timed = "made_at" in inspect.signature(read.read).parameters
    xs, ledger = read.read(root, lists, **(dict(made_at=at) if timed else {}))
    made = dict(at=at, source="records")
    view, pairs, where = choose(xs, lists, made=made)
    faults = table.faults(xs, lists, view, pairs, read.went(ledger, where), where=where, records=ledger)
    if not save:
        assert not faults, faults[:1]
        for i in excluded:
            assert xs[i]["broken"] and isinstance(where[xs[i]["id"]], str), xs[i]["id"]
    kept = [x for i,x in enumerate(xs) if i not in excluded]
    fields = ("id set start day began passes notes broken in_sequence answer").split()
    launches = [{k:x.get(k) for k in fields} for x in kept]
    clean, _, _ = choose(kept, lists, made=made)
    return dict(launches=launches, numbers=clean["numbers"], rows=clean["rows"], faults=bool(faults))


def values(snapshot):
    return {i:(n["values"], n["day"], n["runs"], n["passes"]) for i,n in snapshot["numbers"].items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--save", action="store_true")
    parser.add_argument("--build", action="store_true")
    parser.add_argument("--only", nargs="+", help="limit comparisons to the named cases")
    parser.add_argument("--form", choices=("old", "new"))
    args = parser.parse_args()
    args.directory.mkdir(exist_ok=True)
    lists = read_lists.read()
    failed, count, repaired, build_failures = [], 0, [], []
    for form in ([args.form] if args.form else ("old", "new")):
        for label, rows, at, excluded in cases(form):
            if args.only and label not in args.only:
                continue
            name = form + "-" + label
            path = args.directory / (name.replace(":", "_") + ".json")
            count += 1
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "records"
                # An impossible start leaves the others as if its record was not there.
                absent = excluded if args.save and not label.startswith(("rates", "runner", "overflow", "sample")) else []
                for i,(group,d) in enumerate(rows):
                    if i in absent:
                        continue
                    folder = root / group
                    if form == "old":
                        folder /= "app-path-new"
                    folder.mkdir(parents=True, exist_ok=True)
                    d["id"] = str(i)
                    (folder / f"{i}.json").write_text(json.dumps(d), encoding="utf-8")
                try:
                    try:
                        got = compare(root, lists, at, [] if absent else excluded, args.save)
                    except ValueError as exc:
                        if not args.save or label != "overflow" or "Fraction: 'inf'" not in str(exc):
                            raise
                        print("Baseline cannot read overflowing milliseconds. Comparing its three controls.")
                        (folder / "3.json").unlink()
                        got = compare(root, lists, at, [], True)
                    if args.build:
                        report = Path(tmp) / "report.json"
                        run = subprocess.run([sys.executable, "-B", "next/make.py", "--records", str(root),
                                              "--out", str(Path(tmp)/"page"), "--made-at", at,
                                              "--report", str(report)], capture_output=True)
                        got["exit"] = run.returncode
                        if run.returncode:
                            build_failures.append(name)
                        if not args.save and run.returncode:
                            raise AssertionError(report.read_text() if report.exists() else run.stderr.decode()[-350:])
                    if args.save:
                        path.write_text(json.dumps(got), encoding="utf-8")
                        continue
                    expected = json.loads(path.read_text(encoding="utf-8"))
                    if values(got) != values(expected):
                        raise AssertionError("different numbers")
                    for key in ("launches", "numbers", "rows"):
                        if json.loads(json.dumps(got[key])) != expected[key]:
                            if expected["faults"] and key != "launches" and label in (
                                    "mixedturn", "different-offsets", "19:00:00z", "19:00:00.1z", "19:00:00.1+0000"):
                                repaired.append(name)
                                break
                            raise AssertionError(key)
                except Exception as exc:
                    print(name, str(exc)[:400], flush=True)
                    failed.append(name)
    if args.build:
        print("Unsuccessful page builds", build_failures)
    print(count, "cases,", len(failed), "failures. Changed order on baseline checker failures", repaired)
    return bool(failed)


if __name__ == "__main__":
    sys.exit(main())
