#!/usr/bin/env python3
"""conditions.gpuState of one launch (run_cell.gpu_state): the two reads around the engine, on each kind of GPU file."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_cell


def console(start, end):
    """A launch's console: {file: text} read before the engine and after it, then the engine's own output."""
    lines = [f"GPUSTATE {when} {name} {line}" for when, files in (("start", start), ("end", end))
             for name, text in files.items() for line in text.splitlines()]
    return "\n".join(lines + ["===ENGINE_OUTPUT===", "GPUSTATE start max_clock_mhz 1", "EXIT_CODE=0"])


ADRENO = {"max_clock_mhz": "1300", "thermal_pwrlevel": "0", "temp": "41200", "freq_table_mhz": "1300 1050 902 "}


class GpuState(unittest.TestCase):
    def test_adreno_time_at_each_clock_is_the_difference(self):
        got = run_cell.gpu_state(console({**ADRENO, "gpu_clock_stats": "5000000 700 100 "},
                                         {**ADRENO, "max_clock_mhz": "726", "thermal_pwrlevel": "7", "temp": "73900",
                                          "gpu_clock_stats": "14000000 1000700 100 "}))
        self.assertEqual(got, {"maxClockMHz": 1300, "thermalLevel": 0, "startTempC": 41.2, "endTempC": 73.9,
                               "topClockMHz": 1300, "msAtClockMHz": {"1300": 9000, "1050": 1000}, "meanClockMHz": 1275})

    def test_mali_and_devfreq_tables(self):
        mali = run_cell.gpu_state(console({"time_in_state": "  890000   5000\n  150000  70000"},
                                          {"time_in_state": "  890000   9000\n  150000  70000"}))
        self.assertEqual(mali, {"topClockMHz": 890, "msAtClockMHz": {"890": 4000}, "meanClockMHz": 890})
        table = "     From  :   To\n           : 302000000 1100000000   time(ms)\n{}\nTotal transition : 10"
        devfreq = run_cell.gpu_state(console(
            {"trans_stat": table.format("* 302000000:   0   5   100000\n  1100000000:   5   0   2000")},
            {"trans_stat": table.format("  302000000:   0   6   100000\n* 1100000000:   5   0   8000")}))
        self.assertEqual(devfreq, {"topClockMHz": 1100, "msAtClockMHz": {"1100": 6000}, "clockTimeIncludesRest": True})

    def test_a_phone_without_a_clock_counter_gives_its_heat(self):
        level, warm, cool = ("CoolingDevice{mValue=2, mType=3, mName=thermal-gpufreq-0}", "Temperature{mValue=53.000004, mType=1, mName=G3D, mStatus=0}",
                             "Temperature{mValue=28.000002, mType=1, mName=G3D, mStatus=0}")
        got = run_cell.gpu_state(console({"heat": f"{cool}\n{level}"}, {"heat": f"{warm}\n{level}"}))
        self.assertEqual(got, {"thermalLevel": 2, "startTempC": 28.0, "endTempC": 53.0})

    def test_same_clock_but_different_counters(self):
        start = {"temp": "31", "time_in_state": "890000 5000"}
        end = {"trans_stat": "890000000: 0 9000"}
        self.assertEqual(run_cell.gpu_state(console(start, end)), {"startTempC": 31})
        start["trans_stat"] = "890000000: 0 8000"
        self.assertEqual(run_cell.gpu_state(console(start, end)),
                         {"startTempC": 31, "topClockMHz": 890, "msAtClockMHz": {"890": 1000}, "clockTimeIncludesRest": True})

    def test_a_counter_that_went_down_says_nothing(self):
        got = run_cell.gpu_state(console({**ADRENO, "gpu_clock_stats": "5000 0 0"}, {**ADRENO, "gpu_clock_stats": "4000 0 0"}))
        self.assertNotIn("msAtClockMHz", got)
        self.assertEqual(got["maxClockMHz"], 1300)

    def test_a_phone_that_shows_nothing_keeps_the_record_as_it_was(self):
        self.assertEqual(run_cell.gpu_state(console({}, {})), {})
        self.assertNotIn("gpuState", run_cell.cpu_conditions(console({}, {}))[0])


    def test_idle_clock_counts_rest_and_cooling_reports_frequency(self):
        heat = "CoolingDevice{mValue=3000000, mType=3, mName=gpu}"
        table = "From : To\n: 400000000 900000000 time(ms)\n* 400000000: 0 1 {}\n900000000: 1 0 600"
        got = run_cell.gpu_state(console({"heat": f"Temperature{{mValue=31, mType=1, mName=GPU, mStatus=0}}\n{heat}", "trans_stat": table.format(1000)},
                                         {"heat": heat, "trans_stat": table.format(4000)}))
        self.assertEqual(got, {"startTempC": 31.0, "topClockMHz": 900, "msAtClockMHz": {"400": 3000}, "clockTimeIncludesRest": True})


if __name__ == "__main__":
    unittest.main()
