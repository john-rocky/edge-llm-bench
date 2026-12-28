"""same-state-rule on a phone: what other programs took of the cores, per launch and per pass (run_cell.beside_cores).

Synthetic traces put a competing process on an engine core during the first pass."""

import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_cell  # noqa: E402

START, END = 1002, 1082
START_2, END_2 = 1200, 1205
OPEN, CLOSE = 1000, 1206


def launch(helper=1.0, elsewhere=0.1, allowed="4-7", engine="llama-server", driver=0.0, lost=()):
    """The sampler's lines of that launch: helper = the share of one engine core another program takes in pass 1, elsewhere = the
    share of core 1 a second one takes all the time, driver = cores of the GPU driver's threads in the passes."""
    lines, cores, used, gpu, at = [], {c: 1000.0 * c for c in range(9)}, 0.0, 0.0, OPEN
    lines += ["GPUSTATE start temp 28", f"Cpus_allowed_list:\t{allowed}"]
    while at < CLOSE:
        first, second = START <= at < END, START_2 <= at < END_2
        started = at > OPEN
        busy = sum(cores.values())
        lines.append(f"BUSY {at:.6f} {round((busy - 5) * 100)} 200 200 0 50 50 {round(used * 100) if started else '-'} "
                     f"{round(gpu * 100)} {2 if used > 4 else 0} " + " ".join(f"{c}:{round(t * 100)}" for c, t in cores.items() if c not in lost))
        step = 0.55
        cores[1] += elsewhere * step
        for c in range(4, 8):
            cores[c] += (first or second) * step
        used += ((4 - helper) if first else 4 if second else 0) * step
        cores[0] += driver * step * (first or second)
        gpu += driver * step * (first or second)
        at += step
    lines.append(f"BESIDEOF 910 {engine}")
    lines += [f"BESIDE from {OPEN} to {END + 2:.6f}", f"BESIDE {round(100 * elsewhere * (END + 2 - OPEN))} 1 - 50 another app"]
    if helper:
        lines.append(f"BESIDE {round(100 * helper * (END - START))} 5 bench 901 sh")
    lines += [f"BESIDE bench {round(100 * helper * (END - START)) + 8}", f"BESIDE from {END + 2:.6f} to {CLOSE}",
              f"BESIDE {round(100 * elsewhere * (CLOSE - END - 2))} 1 - 50 another app", "BESIDE bench 9"]
    return "\n".join(lines + ["===ENGINE_OUTPUT===", "BUSY 1 2 3 4 5 6 7 8 9 10", "EXIT_CODE=0"])


class BesideCores(unittest.TestCase):
    def test_a_helper_on_an_engine_core_is_seen_in_its_pass_only(self):
        console = launch()
        one, two = (run_cell.beside_cores(console, *t) for t in ((START, END), (START_2, END_2)))
        self.assertAlmostEqual(one["besideEngineCores"], 1.0, delta=0.02)
        self.assertAlmostEqual(one["besideCores"], 1.1, delta=0.02)      # of nine cores: 12 %, which looks like nothing
        self.assertEqual(one["besideOver"], "pass")
        self.assertAlmostEqual(one["engineCores"], 3.0, delta=0.05)     # four threads, and one of their cores is taken
        self.assertAlmostEqual(two["engineCores"], 4.0, delta=0.7)      # allow one sample at either end
        self.assertEqual((one["engineMajorFaults"], two["engineMajorFaults"]), (2, 0))
        self.assertEqual((one["besideBenchPercent"], two["besideBenchPercent"]), (95, 0))
        self.assertEqual(one["besideOnEngineCores"], {"name": "bench sh", "percent": 95, "bench": True, "lastCore": 5})
        self.assertEqual(one["besideNames"], ["bench sh:95%", "another app:10%"])
        self.assertEqual({c: one["coreBusyPercent"][c] for c in "0145"}, {"0": 0, "1": 10, "4": 99, "5": 99})
        self.assertLess(two["besideEngineCores"], 0.02)
        self.assertAlmostEqual(two["besideCores"], 0.1, delta=0.02)
        self.assertNotIn("besideOnEngineCores", two)
        self.assertEqual(two["besideNames"], ["another app:10%"])

    def test_the_gpu_driver_works_for_the_engine(self):
        one = run_cell.beside_cores(launch(helper=0, driver=0.5), START, END)
        self.assertAlmostEqual(one["besideCores"], 0.1, delta=0.02)
        self.assertNotIn("mali", str(one["besideNames"]))

    def test_the_launch_and_its_record(self):
        conditions, _ = run_cell.cpu_conditions(launch(), "f0")
        self.assertEqual((conditions["besideOver"], conditions["cpusAllowedList"]), ("launch", "4-7"))
        self.assertAlmostEqual(conditions["besideEngineCores"], (END - START) / (CLOSE - OPEN), delta=0.02)

    def test_what_was_not_read_is_left_out(self):
        self.assertEqual(run_cell.beside_cores("===ENGINE_OUTPUT===\nEXIT_CODE=0"), {})
        self.assertEqual(run_cell.beside_cores(launch(engine="timeout")), {})             # the engine was not found
        self.assertEqual(run_cell.beside_cores(launch(), None, None)["besideOver"], "launch")
        self.assertEqual(run_cell.beside_cores(launch(), START, None), {})                # the pass did not end
        self.assertEqual(run_cell.beside_cores(launch(), CLOSE + 5, CLOSE + 9), {})       # nothing was read in it
        lost = run_cell.beside_cores(launch(lost=(5,)), START, END)                       # an engine core went off line
        self.assertNotIn("besideEngineCores", lost)
        self.assertIn("besideCores", lost)

    def test_the_engine_on_every_core(self):
        one = run_cell.beside_cores(launch(allowed="0-8"), START, END)
        self.assertEqual(one["besideEngineCores"], one["besideCores"])

    def test_lines_that_ran_into_each_other_are_passed_over(self):
        broken = launch().replace("BUSY 1020", "BUSY 10BUSY20", 1)
        self.assertAlmostEqual(run_cell.beside_cores(broken, START, END)["besideEngineCores"], 1.0, delta=0.02)

    def test_both_lists_need_processes(self):
        header = "PID UID PSR TIME+ NAME"
        full = header + "\n50 1000 1 71:28.00 system_server"
        for first, last in (("", full), (header, full), (full, ""), (full, header)):
            script = run_cell.BESIDE_READ + 'ps() { printf "%s\\n" "$later"; }; list=$1; later=$2; lt=100; EPOCHREALTIME=120; beside_mark'
            shown = subprocess.run(["sh", "-c", script, "sh", first, last], capture_output=True, text=True, check=True)
            self.assertEqual((shown.stdout, shown.stderr), ("", ""))
            log = SHARED.split("BESIDE from")[0] + shown.stdout
            self.assertEqual(run_cell.beside_cores(log)["besideCores"], 0.85)

    def test_the_phone_prints_no_list_of_its_programs(self):
        """BESIDE_READ's own text in a shell: of all processes only those with 1 % of a core or more since the last list, and
        an app by no name: user ids from 10000 on, also those of a second user (1099012)."""
        listed = ("  PID   UID PSR     TIME+ NAME", "   50  1000   1  71:27.27 system_server", "   60 10123   2   0:01.00 com.example.notes",
                  "   70     0   3   9:59.99 [kgsl_hwsched]", "   80  2000   5   0:08.09 sh", "   90  2000   4   0:03.00 engine",
                  "  100 10200   0   5:00.00 gone")
        later = ("  PID   UID PSR     TIME+ NAME", "   50  1000   4  71:28.09 system_server", "   60 10123   2   0:01.04 com.example.notes",
                 "   70     0   3  10:20.00 [kgsl_hwsched]", "   80  2000   6   0:09.10 sh", "   90  2000   4   0:20.00 engine",
                 "  100 10200   7   0:00.40 com.example.chat", "  110  2000   5   0:00.12 grep", "  120 10088   1   0:00.55 com.android.vending",
                 "  130 1099012   3   0:00.30 webview:sandboxed")
        script = run_cell.BESIDE_READ + "ps() { case $1 in -s) printf ' PID\\n 80\\n 110\\n';; *) cat <<X\n" + "\n".join(later) + (
            "\nX\n;; esac; }; list=$(cat <<X\n" + "\n".join(listed) + "\nX\n); sid=1; epid=90; lt=100.5; EPOCHREALTIME=125.75; beside_mark; echo \"$lt\"")
        shown = subprocess.run(["sh", "-c", script], capture_output=True, text=True)
        self.assertEqual((shown.stdout.splitlines(), shown.stderr), (
            ["BESIDE from 100.5 to 125.75", "BESIDE 82 4 - 50 system_server", "BESIDE 101 6 bench 80 sh", "BESIDE 40 7 - 100 another app", "BESIDE 55 1 - 120 another app",
             "BESIDE 30 3 - 130 another app", "BESIDE bench 113", "125.75"], ""))

    def test_a_run_of_two_launches_takes_the_one_with_more_beside_it(self):
        runs = [{"console": "", "exitCode": 0, "rssMB": [], "cpuCond": run_cell.cpu_conditions(launch(helper=h), "f0")[0]} for h in (0.0, 1.0)]
        most = max((r["cpuCond"] for r in runs), key=lambda c: (c.get("besideEngineCores", c["besideCores"]), c["besideCores"]))
        self.assertGreater(most["besideEngineCores"], 0.3)


# The engine and a helper share one core in the first pass. Background work continues on other cores.
SHARED = """Cpus_allowed_list: 4
BUSY 100 0 0 0 0 0 0 0 0 0 0:0 1:0 4:0
BUSY 110 1600 0 0 0 0 0 500 0 0 0:300 1:300 4:1000
BUSY 120 3200 0 0 0 0 0 1500 0 0 0:600 1:600 4:2000
BESIDEOF 90 engine
BESIDE from 100 to 110
BESIDE 500 4 bench 80 md5sum
BESIDE bench 500
BESIDE from 110 to 120
BESIDE bench 0
===ENGINE_OUTPUT==="""
PASSES = ((100, 110), (110, 120))


class AnswerOfAPhone(unittest.TestCase):
    def test_only_the_masks_of_this_pass_count(self):
        log = SHARED.replace("list: 4", "list: 1,4").replace("BUSY 110", "Cpus_allowed_list: 4\nBUSY 110")
        log = log.replace("BUSY 120", "Cpus_allowed_list: 1,4\nBUSY 120")
        self.assertEqual(run_cell.beside_cores(log, 111, 119)["besideEngineCores"], 0)
        wider = SHARED.replace("BUSY 110", "Cpus_allowed_list: 1,4\nBUSY 110")
        self.assertEqual(run_cell.beside_cores(wider, 101, 119)["besideEngineCores"], 0.55)
        self.assertEqual(run_cell.beside_cores(log)["besideEngineCores"], 0.55)

    def test_a_later_mask_cannot_fill_in_for_a_missing_one(self):
        log = SHARED.replace("Cpus_allowed_list: 4\n", "").replace("BUSY 120", "Cpus_allowed_list: 4\nBUSY 120")
        row = run_cell.beside_cores(log)
        self.assertIn("besideOnEngineCores", row)
        one = run_cell.beside_cores(log, 100, 110)
        self.assertNotIn("besideEngineCores", one)
        run_cell.apply_pass_conditions(row, one, False)
        self.assertNotIn("besideEngineCores", row)
        self.assertNotIn("besideOnEngineCores", row)
        self.assertEqual((row["besideCores"], row["besideNames"]), (1.1, ["bench md5sum:50%"]))

    def test_only_the_seconds_seen_in_a_pass(self):
        for start, end, span in ((110, 120.5, [0, 10]), (98, 110, [2, 12]), (98, 125, [2, 22]), (100, 120, "pass")):
            self.assertEqual(run_cell.beside_cores(SHARED, start, end)["besideOver"], span)
        row = run_cell.beside_cores(SHARED)
        one = run_cell.beside_cores(SHARED, 120, 121)
        self.assertEqual(one, {})
        run_cell.apply_pass_conditions(row, one, False)
        self.assertEqual(row["besideOver"], "launch")

    def test_a_helper_that_shares_the_engines_core(self):
        one, two = (run_cell.beside_cores(SHARED, *p) for p in PASSES)
        self.assertAlmostEqual(one["besideEngineCores"], 0.5, delta=0.06)     # the two share one core
        self.assertLess(two["besideEngineCores"], 0.03)
        self.assertEqual((one["besideOnEngineCores"]["name"], one["besideOnEngineCores"]["lastCore"]), ("bench md5sum", 4))
        # the other cores stay busy while the engine has its core to itself
        self.assertGreater(two["besideCores"], 0.4)
        self.assertGreater(two["coreBusyPercent"]["0"] + two["coreBusyPercent"]["1"], 40)


if __name__ == "__main__":
    unittest.main()
