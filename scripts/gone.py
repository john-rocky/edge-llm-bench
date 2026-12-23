#!/usr/bin/env python3
"""What a command that is gone answers: one line with what to type now, exit 2, nothing else.

The answers go when the pinned LiteRT-LM (android_pins in android/engine-pins.json) is newer than LAST:
  git rm scripts/gone.py scripts/longctx_day0.sh scripts/longctx_ladder_diff.py scripts/regression_report.py
and take "gone" out of scripts/regression_diff.py (import and call) and scripts/regression_diff_selftest.py (import and class Gone).
"""
import os
import sys

LAST = "v0.21.0"

NOW = {
    "longctx_day0.sh": "ROUNDS=8 RUNS=2 BASE_COOLDOWN=10 ./bench regress matrices/dashboard-longctx-v1.cells --platform mac --engine litert-lm "
                       "--version <version> --baseline campaign:<folder of the older run> (docs/day0-npu-dynamic-kv-v1.md has the full line for each device)",
    "longctx_ladder_diff.py": "./bench dashboard --cells matrices/dashboard-longctx-v1.cells (DASHBOARD.md then has a row for each context size; against an "
                              "older run: ./bench digest --subject litert-lm --run <folder of results/raw> --baseline campaign:<older folder> --print )",
    "regression_report.py": "./bench regress <list> --engine <runtime> --version <version> --baseline engine:<older version> --report (for runs that are "
                            "stored already: ./bench digest --subject <runtime> --run <folder of results/raw> --baseline engine:<older version> "
                            "--out results/regression-reports/<name> )",
    "regression_diff.py device": "./bench digest --subject <runtime> --run <folder of results/raw> --baseline engine:<older version> --print",
}


def say(command):
    print(f"scripts/{command} is gone. Type this instead: {NOW[command]}", file=sys.stderr)
    sys.exit(2)


if __name__ == "__main__":
    say(os.path.basename(sys.argv[1]))
