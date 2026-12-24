"""Device state probes over adb (Pixel-class Android).

Thermal vocabulary: Android reports an integer status (0 = THERMAL_STATUS_NONE
… 6 = SHUTDOWN). We map 0 -> "nominal" so the repo's nominal-gate tooling works
unchanged, and record the raw integer alongside — the mapping is disclosed in
methodology/android.md, not silent.
"""
import re
import subprocess
import os
import sys
import time

NO_ADB = ("adb is not on PATH: install Android's platform-tools "
          "(https://developer.android.com/tools/releases/platform-tools). Nothing was measured.")

THERMAL_NAMES = {0: "nominal", 1: "light", 2: "moderate", 3: "severe",
                 4: "critical", 5: "emergency", 6: "shutdown"}


def adb(args, serial=None, timeout=30, retries=3, until=None):
    """adb with transient-drop tolerance: a USB renegotiation mid-campaign
    (measured: the probe between two cells) used to kill the whole run. On
    failure, wait for the device to re-enumerate and retry; only after
    `retries` consecutive failures does the error propagate. A command that
    is retried says so once on stderr (the campaign log):
    `adb retry after device loss: <command head> (<error>)`.

    retries=1 = no retry: run_cell.run_once passes it for the engine shell,
    which must never run twice — on 2026-10-07 the Pixel 8a rebooted under a
    running engine, the shell was replayed after wait-for-device on the
    rebooted phone, and the replay's record read as one run.

    until (epoch seconds): the command, its retries and the waits between them
    are over by then; a try still running is killed (TimeoutExpired)."""
    cmd = ["adb"] + (["-s", serial] if serial else []) + args
    if os.environ.get("BENCH_SESSION_DEADLINE"):
        timeout = min(timeout, max(1, float(os.environ["BENCH_SESSION_DEADLINE"]) - time.time() - 1))
    if os.environ.get("BENCH_STRICT_SMOKE") == "1":
        # A failed engine shell must never be replayed after a USB loss.
        return subprocess.check_output(cmd, text=True, errors="replace", timeout=timeout)
    last = None

    def capped(seconds):
        """`seconds`, or what `until` leaves of them; TimeoutExpired when it leaves none."""
        if until is None:
            return seconds
        if time.time() >= until:
            raise subprocess.TimeoutExpired(cmd, timeout)
        return min(seconds, until - time.time())
    for attempt in range(retries):
        try:
            return subprocess.check_output(cmd, text=True, errors="replace",
                                           timeout=capped(timeout))
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
            last = e
            if retries == 1:
                break  # no wait-for-device either: nothing is re-run
            capped(0)
            if attempt == 0:
                why = (f"exit {e.returncode}" if isinstance(e, subprocess.CalledProcessError)
                       else f"timeout {e.timeout:g} s")
                print(f"adb retry after device loss: {' '.join(cmd)[:120]} ({why})",
                      file=sys.stderr, flush=True)
            wait = ["adb"] + (["-s", serial] if serial else []) + ["wait-for-device"]
            try:
                subprocess.run(wait, timeout=capped(60), check=False)
            except subprocess.TimeoutExpired:
                pass
    raise last


def getprop(name, serial=None):
    return adb(["shell", "getprop", name], serial).strip()


def device_info(serial=None):
    return {
        "modelIdentifier": getprop("ro.product.model", serial),          # "Pixel 8a"
        "systemName": "Android",
        "systemVersion": getprop("ro.build.version.release", serial),
        "securityPatch": getprop("ro.build.version.security_patch", serial),
        # as in the build's fingerprint, "BP1A.250405.007.B1/13240308": an update can keep the patch
        "systemBuild": "/".join(filter(None, (getprop(f"ro.build.{key}", serial) for key in ("id", "version.incremental")))),
        "soc": getprop("ro.soc.model", serial),                          # "Tensor G3"
        "product": getprop("ro.product.device", serial),                 # "akita"
    }


def battery(serial=None):
    out = adb(["shell", "dumpsys", "battery"], serial)
    level = re.search(r"level: (\d+)", out)
    status = re.search(r"status: (\d+)", out)
    plugged = re.search(r"(AC|USB|Wireless) powered: true", out)
    temperature = re.search(r"temperature:\s*(-?\d+)", out)
    return {
        "batteryLevel": int(level.group(1)) / 100 if level else None,
        # dumpsys status: 2=charging 3=discharging 4=not-charging 5=full
        "batteryState": ("charging" if plugged else "unplugged"),
        "rawStatus": int(status.group(1)) if status else None,
        "temperatureC": int(temperature.group(1)) / 10 if temperature else None,
    }


# battery_wait: how long a launch waits for the battery to cool at most, and how often it looks (seconds)
BATTERY_WAIT, BATTERY_POLL = int(os.environ.get("BATTERY_WAIT", "900")), 30


def battery_wait(limit, serial=None, until=float("inf")):
    """Wait until the phone's battery is at `limit` degrees C or less, BATTERY_WAIT at most and not past `until` (epoch
    seconds: the last moment the launch may start) -> "" when it may start, else why not, as a reason of SKIPPED.txt. It
    keeps a phone from heat; run_cell.wait_cool is a measuring condition: it runs the launch all the same and marks it."""
    began = time.time()
    while True:
        temp, now = battery(serial)["temperatureC"], time.time()
        cool = temp is not None and temp <= limit
        said = "unread" if temp is None else f"{temp:.1f}C"
        if now > until:
            return ("" if cool else f"battery-{said}-over-{limit}C-and-") + "no-time-left-before-the-phone-goes-back"
        if cool:
            return ""
        if now - began >= BATTERY_WAIT:
            return f"battery-{said}-over-{limit}C-after-{BATTERY_WAIT / 60:.0f}-min"
        print(f"battery gate: {said}, a launch starts at {limit}C or less: waiting", flush=True)
        time.sleep(max(min(BATTERY_POLL, began + BATTERY_WAIT - now, until - now), 0.1))


def thermal_status(serial=None):
    out = adb(["shell", "dumpsys", "thermalservice"], serial)
    m = re.search(r"Thermal Status: (\d+)", out)
    raw = int(m.group(1)) if m else None
    return raw, THERMAL_NAMES.get(raw, f"unknown({raw})")


def wakefulness(serial=None):
    """PowerManager's mWakefulness: "Awake" / "Dozing" / "Asleep" /
    "Dreaming"; None when dumpsys prints no such line."""
    out = adb(["shell", "dumpsys power 2>/dev/null | grep -E 'mWakefulness=' | head -1"], serial)
    m = re.search(r"mWakefulness=(\w+)", out)
    return m.group(1) if m else None


def stay_on_while_plugged_in(serial=None):
    """The developer option "Stay awake" as the phone holds it (settings
    global stay_on_while_plugged_in: "0" = off, otherwise a bitmask of the
    power sources that keep the screen on); None when nothing is printed."""
    lines = adb(["shell", "settings get global stay_on_while_plugged_in"], serial).strip().splitlines()
    return lines[-1].strip() if lines else None


def screen_conditions(serial=None):
    """conditions.screen / screenSource / stayOnWhilePluggedIn for one launch,
    read right before it. Same form as scripts/vl_response_android.py: "on-usb"
    only when Awake, else "off-usb (mWakefulness=<state>)". On and off are both
    admissible for speed cells (the display is not used; the session anchor
    decides the sitting), so the state is recorded, never enforced.
    BENCH_ROUND_WAKEFULNESS (run_campaign.py's sitting mode, one dumpsys power
    read per round, its mWakefulness line kept in power_roundNN.txt) wins with its raw value, and
    then no extra adb call is made."""
    env = os.environ.get("BENCH_ROUND_WAKEFULNESS")
    if env:
        return {"screen": env, "screenSource": "env"}
    state = wakefulness(serial)
    if state is None:
        screen = "unknown (no mWakefulness line in dumpsys power)"
    else:
        screen = "on-usb" if state == "Awake" else f"off-usb (mWakefulness={state})"
    return {"screen": screen, "screenSource": "measured",
            "stayOnWhilePluggedIn": stay_on_while_plugged_in(serial)}
