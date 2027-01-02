#!/usr/bin/env python3
"""The Mac week with two published programs and a newer list. No network, Mac or model."""
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tarfile
import unittest
from unittest.mock import patch

import test_this_mac as fixture
import this_mac as mac
import week

TAG = "v9.1.0"
ROW = fixture.CELLS.splitlines()[1]
OTHER = fixture.CELLS.splitlines()[4]


class Follows(unittest.TestCase):
    model_files = fixture.WeekTest.model_files
    session = fixture.WeekTest.session
    calls = fixture.WeekTest.calls

    def setUp(self):
        fixture.WeekTest.setUp(self)
        self.cells.write_text(ROW + "\n")
        (self.top / "engine-pins.json").write_text(json.dumps({"litert-lm": {"version": mac.mac_program.pinned_tag()}}))
        # Give the real runner a checkout and a private .build/beside, empty until setup checks the archive.
        repo = self.top / "repo"
        shutil.copytree(mac.ROOT / "scripts", repo / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("prompts", "schema", "android", "ops", "releases", "environment.lock.json"):
            (repo / name).symlink_to(mac.ROOT / name)
        self.results = self.top / "results"
        self.index = mac.mac_program.release_index()
        self.archive = None
        for change in (patch.object(mac, "ROOT", repo),
                       patch.object(mac.bench_setup.pin_bump, "urlopen", lambda *a, **kw: io.BytesIO(self.archive)),
                       patch.object(week.release, "INDEX", week.release.pin_bump.PUBLIC_INDEX),
                       patch.object(week.release, "read_index", lambda: self.index)):
            change.start()
            self.addCleanup(change.stop)
        self.publish()

    def publish(self, tag=TAG, harness="r4", crash=False):
        name = f"mac-{tag}.tar.gz"
        body = fixture.PROGRAM.replace("harness=r4", f"harness={harness}")
        if crash:
            body = body.replace('if act == "crash":', 'if True:')
        versions = {"litert-lm": {"version": tag}, "llama.cpp": {"version": "b222"}, "mlx-swift": {"version": "new"}}
        files = {"yardstick": body, "engine-pins.json": json.dumps(versions)}
        files["BUNDLE.sha256"] = "".join(f"{hashlib.sha256(text.encode()).hexdigest()}  {file}\n" for file, text in files.items())
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w:gz") as tar:
            for file, text in files.items():
                entry = tarfile.TarInfo("program/" + file)
                entry.mode, entry.size = 0o755, len(text.encode())
                tar.addfile(entry, io.BytesIO(text.encode()))
        self.archive = data.getvalue()
        archive = {"name": name, "bytes": len(self.archive), "sha256": hashlib.sha256(self.archive).hexdigest()}
        self.index["latest"]["macos-arm64"][tag] = {"standard": {"tag": tag, "archives": [name]}}
        self.index["releases"].append({"tag": tag, "platform": "macos-arm64", "archives": [archive], "engines": versions})

    def context(self, run="0001", new_models=False, **settings):
        path = self.top / "cloud-week.json"
        path.write_text(json.dumps({"devices": [mac.DEVICE], "results": "results", "new_models": new_models,
                                    "lists": {} if new_models else {mac.DEVICE: str(self.cells)}, mac.DEVICE: settings}))
        s = week.settings.load(path, env={})
        w = week.outside_a_run(s, self.log.append, week.Folder(s["results"]), s["devices"])
        self.week = w
        w.run = run
        ctx = week.Context(w, mac.DEVICE)
        ctx.dry_run = True
        ctx.tell = lambda *a: None
        return ctx

    def night(self, run="0001", **settings):
        ctx = self.context(run, **settings)
        ctx.dry_run = False
        result = self.result = mac.run(ctx, mac=self.mac)
        self.mac.pass_time(7 * week.DAY)
        self.folder = Path(result["folders"][-1])
        self.doc = self.session(self.folder)
        if result["state"] == "failed":
            self.fail((self.log, (self.folder / "runner.log").read_text()))
        return self.doc["jobs"][0]["launches"]

    def look(self, fetch=False, **switches):
        """Start between weeks, with the same files as the week. Keep the text that would go to tell."""
        path = self.top / "cloud-week.json"
        mac.write_json(path, {"devices": [mac.DEVICE], "results": "results", "lists": {mac.DEVICE: str(self.cells)}, **switches})
        self.settings = week.settings.load(path, env={})
        runs = {"0000": {"kind": "week", "epoch": self.mac.now - week.DAY, "devices": [mac.DEVICE],
                         "started": week.session.iso(self.mac.now - week.DAY), "end": {"numbers": True}}}

        def tell(w, device, path):
            self.notices.extend(Path(path).read_text().splitlines())

        with patch.object(week.Folder, "now", lambda store: self.mac.now), patch.object(mac.quiet_mac, "Mac", lambda: self.mac), \
                patch.object(week.Week, "pages"), patch.object(week.Week, "tell", tell):
            return week.mac_look(self.settings, week.Log(self.settings), self.index, runs, fetch=fetch)

    def test_a_look_runs_the_program_the_week_now_runs_alone(self):
        self.index["releases"] = self.index["releases"][-1:]
        self.night(beside_models=0)
        self.assertIsNone(self.look())
        self.publish("v9.2.0")
        self.assertEqual(self.look()[0], 0, self.notices)
        folder, = (self.results / "raw").glob("*-mac-look")
        pair, = json.loads((folder / "beside_pairs.json").read_text())["pairs"]
        self.assertEqual((pair["pinned"], pair["tag"]), (TAG, "v9.2.0"))
        self.assertEqual(self.session(folder)["engines"]["litert-lm"], [TAG, "v9.2.0"])

    def test_a_weekly_pair_ends_only_a_look_that_began(self):
        self.night()
        self.assertIsNone(self.look())
        self.assertFalse(self.notices)
        path = self.results / "state/mac-week/looks.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        mac.write_json(path, {TAG: {"runtime": "litert-lm", "tag": TAG, "night": 2, "first": "earlier"}})
        self.assertEqual(self.look(), (0, f"The look at {TAG} ends here because the week measured it beside the pinned program."))
        self.assertIsNone(self.look())
        line, = self.notices
        self.assertIn(TAG, line)
        self.assertIn("week", line)
        self.assertEqual(len(self.calls()), 4)

    def test_a_download_alone_begins_no_look(self):
        self.assertEqual(self.look(fetch=True)[0], 0)
        self.night()
        self.assertIsNone(self.look())
        self.assertFalse(self.notices)
        self.assertEqual(len(self.calls()), 4)

    def test_a_refused_weekly_pair_still_needs_a_look(self):
        self.publish("v9.2.0", harness="other")
        self.assertEqual(self.night()[1]["state"], "failed")
        result = self.look()
        self.assertIsNotNone(result)
        self.assertEqual(result[0], 4)
        self.assertIn("measurement code", self.notices[0])

    def test_a_look_leaves_both_weeks_of_pairs_to_run(self):
        self.assertEqual(self.look()[0], 0, self.notices)
        self.mac.pass_time(week.DAY)
        for run in ("0001", "0002"):
            self.assertEqual([line["state"] for line in self.night(run)], ["measured", "measured"])
        self.assertIn(TAG + " alone", mac.plan(self.context("0003"))["program"])

    def weekly_plan(self):
        s = self.settings
        run = week.outside_a_run(s, self.log.append, week.Folder(s["results"]), s["devices"], dry_run=True)
        return week.Context(run, mac.DEVICE)

    def test_first_look_off_keeps_the_weekly_pair(self):
        self.assertIsNone(self.look(first_look=False))
        self.assertFalse(self.calls())
        ctx = self.weekly_plan()
        self.assertEqual(mac.plan(ctx)["parts"][0]["rows"], [ROW, ROW + " beside=" + TAG])

    def test_new_releases_off_stops_both_comparisons(self):
        self.assertIsNone(self.look(new_releases=False))
        self.assertFalse(self.calls())
        ctx = self.weekly_plan()
        self.assertEqual(mac.plan(ctx)["parts"][0]["rows"], [ROW])

    def test_pair_then_alone(self):
        self.cells.write_text("\n".join(fixture.CELLS.splitlines()[1:4]).replace(" exclude=no-reader-for-it", "") + "\n")
        ctx = self.context()
        plan = mac.plan(ctx)
        self.assertIn(TAG + " beside", plan["program"])
        pinned = mac.mac_program.released_archive()
        with patch.dict(os.environ, BENCH_RELEASES_INDEX=str(next((self.results / "log").glob("*-mac-releases.json")))):
            self.assertEqual(mac.mac_program.released_archive(), pinned)
            self.assertEqual(mac.mac_program.beside_archive("litert-lm", TAG)[0]["tag"], TAG)
        self.assertFalse((mac.ROOT / ".build").exists())
        self.assertEqual(mac.fetch_all(ctx), [])
        self.assertTrue((mac.ROOT / ".build/beside" / f"mac-{TAG}/yardstick").exists())
        for run in ("0001", "0002"):
            lines = self.night(run)
            self.assertEqual([r["state"] for r in lines[:2]], ["measured", "measured"], self.log)
            self.assertEqual((self.folder / "list.cells").read_text().splitlines()[:2], [ROW, ROW + " beside=" + TAG])
            self.assertEqual(self.doc["rows_with_records"], 4)
            self.assertEqual(len(json.loads((self.folder / "quiet_log.json").read_text())), 4)
            self.assertEqual(len(list(self.folder.glob("*_beside*.jsonl"))), 1)
        self.assertIn((ROW.replace(" runs=4", ""), TAG), week.measured_beside(self.results, mac.DEVICE))
        self.assertIn(TAG + " alone", mac.plan(self.context("0003"))["program"])
        self.night("0003")
        self.assertEqual(self.doc["engines"]["litert-lm"], [TAG])
        self.assertEqual({json.loads(f.read_text().splitlines()[0])["engineVersion"] for f in self.folder.glob("*.jsonl")}, {TAG, "b222", "new"})

    def test_no_release_and_unreadable_index(self):
        ctx = self.context()
        ctx.settings["new_releases"] = False
        self.cells.write_text(f"{ROW}\n{ROW} beside={TAG}\n")
        plan = mac.plan(ctx)
        self.assertEqual((plan["program"], plan["parts"][0]["rows"]), ("", [ROW]))
        self.cells.write_text(ROW + "\n")
        self.index = mac.mac_program.release_index()
        self.assertEqual(len(self.night()), 1)
        with patch.object(week.release, "INDEX", str(self.top / "absent")), patch.object(week.release, "read_index", side_effect=OSError):
            self.night("0002")
        self.assertIn(week.RELEASES, self.doc["list"]["older"])
        self.assertIn("pinned program", self.doc["less"][0])
        self.assertEqual(len(self.calls()), 2)

    def test_wrong_hash(self):
        self.index["releases"][-1]["archives"][0]["sha256"] = "0" * 64
        self.assertEqual(self.night()[0]["state"], "measured")
        self.assertIn("SHA-256", self.doc["less"][0])
        self.assertEqual(len(self.calls()), 1)

    def test_no_disk_and_no_network(self):
        self.free = 0
        with patch.object(mac, "disk_short", return_value=""):
            self.assertEqual(self.night()[0]["state"], "measured")
        self.assertIn("disk", self.doc["less"][0])
        self.free = self.disk
        with patch.object(mac.bench_setup.pin_bump, "urlopen", side_effect=OSError("no network")):
            self.assertEqual(self.night("0002")[0]["state"], "measured")
        self.assertIn("no network", self.doc["less"][0])
        self.assertEqual(len(self.calls()), 2)

    def test_an_older_program_cannot_open_one_file(self):
        self.cells.write_text(f"{ROW}\n{fixture.CELLS.splitlines()[2]}\n{OTHER}\n")
        old = mac.mac_program.pinned_tag()
        name = self.data["models"][0]["files"][0]["file"]
        message = f"LiteRT-LM {old} cannot open {name}"
        program = self.top / "yardstick"
        for n, failure in enumerate(('sys.exit("missing tensor: projection")', 'sys.exit(17)'), 1):
            program.write_text(fixture.PROGRAM.replace('if act == "crash":',
                               f'if model == "{ROW.split()[2]}":\n    {failure}\nif act == "crash":'))
            self.log.clear()
            lines = self.night(f"{n:04d}")
            self.assertEqual(self.result["state"], "partial")
            self.assertFalse(self.result["open"])
            self.assertEqual(self.doc["state"], "partial")
            self.assertEqual([line["state"] for line in lines], ["failed", "failed", "measured"])
            self.assertEqual([line["state"] for line in self.doc["jobs"][1]["launches"]], ["measured", "measured"])
            self.assertEqual(len([s for s in self.log if message in s]), 1, self.log)
            self.assertIn(message, " ".join(self.result["lost"]))
            self.week.pages(self.result["folders"])
            self.assertIn(message, (self.folder / "digest.txt").read_text())
            self.assertNotIn("fallback", self.doc["mac"]["release"])

    def test_program_ends(self):
        self.publish("v9.2.0", crash=True)
        for run, settings in (("0001", {}), ("0002", {"beside_models": 0})):
            lines = self.night(run, **settings)
            self.assertEqual(lines[0]["state"], "measured")
            self.assertIn("pinned program", self.doc["less"][0])
            self.assertEqual(self.doc["rows_with_records"], 1)
            self.assertEqual(len(list(self.folder.glob("*.jsonl"))), 1)
        self.assertEqual(len(self.calls()), 4)

    def test_a_model_the_new_program_cannot_run_is_that_models_result(self):
        self.cells.write_text(f"{ROW}\n{OTHER}\n")
        (self.fake / "litert-lm").write_text("ok\ncrash\ncrash\n")
        self.night(beside_models=0)
        self.assertEqual([j["state"] for j in self.doc["jobs"]], ["complete", "failed"])
        self.assertEqual(self.doc["engines"]["litert-lm"], [TAG])
        self.assertNotIn("pinned program", str(self.doc.get("less")))

    def test_a_pair_that_always_fails_ends_after_four_nights(self):
        self.publish("v9.2.0", crash=True)
        for run in range(1, 5):
            self.assertEqual([line["state"] for line in self.night(f"{run:04d}")], ["measured", "failed"])
        self.assertIn("alone", mac.plan(self.context("0005"))["program"])

    def test_other_protocol(self):
        self.publish("v9.2.0", harness="other")
        for run in ("0001", "0002"):
            old, new = self.night(run)
            self.assertEqual((old["state"], new["state"]), ("measured", "failed"))
            self.assertIn("measurement code", self.doc["rows_without_number"][0]["reason"])
        self.assertEqual(len(self.night("0003")), 1)
        self.assertEqual(self.doc["engines"]["litert-lm"], ["v9.2.0"])

    def test_a_pair_has_its_rest_before_the_first_launch(self):
        """For a pair the runner makes no pass that writes the weight cache, and does not rest before the first launch."""
        sleep = self.top / "quiet/sleep"
        sleep.write_text('#!/bin/sh\necho "slept $1" >&2\n')
        sleep.chmod(0o755)
        self.cells.write_text(ROW.replace(" runs=4", " runs=4 cooldown=60") + "\n")
        self.assertEqual([line["state"] for line in self.night()], ["measured", "measured"], self.log)
        self.assertEqual(self.mac.waits, [60])
        before, first, *others = (self.folder / "runner.log").read_text().split("=== CELL ")
        self.assertNotIn("slept 60", before)
        self.assertNotIn("=== weight cache of ", before)
        self.assertIn("=== cooldown 60s ===\nslept 60\n", first)

    def test_a_pair_does_not_begin_too_late_and_keeps_its_choice(self):
        self.assertFalse(self.night(end_by="01:01"))
        self.assertFalse(self.calls())
        self.index = mac.mac_program.release_index()
        self.publish("v9.3.0")
        self.assertEqual(self.night()[1]["row"], ROW + " beside=" + TAG)

    def test_disturbed_pair(self):
        self.during = [(3.0, None, None)]
        self.assertEqual(self.night()[1]["state"], "measured")
        self.assertEqual(len(list(self.folder.glob("*.disturbed"))), 2)
        self.assertTrue(list((self.folder / "beside").glob("*.disturbed")))
        self.assertEqual(len(self.calls()), 8)

    def test_first_models_and_hours(self):
        self.cells.write_text(f"{ROW}\n{OTHER}\n")
        self.assertEqual([len(p["rows"]) for p in mac.plan(self.context(beside_models=1))["parts"]], [2, 1])
        one = mac.plan(self.context(beside_models=0))["parts"][0]["minutes"] / 60
        self.assertEqual([len(p["rows"]) for p in mac.plan(self.context(hours=one * 1.5))["parts"]], [1])     # the pair goes, the model stays
        plan = mac.plan(self.context(hours=0.01))
        self.assertFalse(plan["parts"])
        self.assertIn("hours", plan["less"][0][1])

    def test_new_list_and_table(self):
        self.index = mac.mac_program.release_index()
        model = self.data["models"][0]
        mid = ROW.split()[2]
        new = mid.replace("litert-community", "another")
        old, repo = model["files"][0]["repo"], new.rsplit("/", 1)[0]
        hub = self.top / "hf/hub"
        (hub / ("models--" + repo.replace("/", "--"))).symlink_to(hub / ("models--" + old.replace("/", "--")))
        table = json.dumps(self.data).replace(old, repo).encode()
        rows = [ROW.replace(mid, new) + " drafter=" + side for side in ("on", "off")]
        helpers = {"litert-lm": {repo: {model["files"][0]["file"]: {"where": "inside"}}}}
        files = {"matrices/mac-weekly-v1.cells": "\n".join(rows).encode(), "models/drafters.json": json.dumps(helpers).encode(),
                 "models/tracked-models.json": table, "models/file-bits.json": mac.model_files.BITS_FILE.read_bytes()}
        def fetched(url, **kw):
            self.assertIn("/commit/", url)
            return files.get(url.split("/commit/")[1], b"{}")
        with patch.object(week.release, "newest_commit", return_value="commit"), patch.object(week.release, "fetched", fetched):
            self.assertEqual([r["state"] for r in self.night(new_models=True)], ["measured", "measured"])
            self.assertIn(new, self.calls()[0])
            files["models/tracked-models.json"] = b"bad"
            ctx = self.context("0002", new_models=True)
            self.assertIn(week.MODELS, ctx.older["older"])
            self.assertEqual(Path(ctx.settings["lists"][mac.DEVICE]), mac.mac_list.CELLS)
            self.assertFalse(ctx.new_mac_list)


if __name__ == "__main__":
    import in_parts
    sys.exit(in_parts.main(small=True))
