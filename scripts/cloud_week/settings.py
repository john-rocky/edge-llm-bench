"""The one settings file of ./bench cloud-week (cloud-week.example.json; docs/cloud-week.md)."""
import calendar
import datetime
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
for _folder in ("scripts", "android/bench", "android/ddp", "android/scripts"):
    if os.path.join(ROOT, _folder) not in sys.path:
        sys.path.insert(0, os.path.join(ROOT, _folder))

THIS_MAC = "this-mac"
THIS_PHONE = "this-phone"
PHONE_SETTINGS = {"serial": "", "start": "01:00", "end_by": "07:00", "hours": 6, "disk_gb": 100, "memory_share": 0.6}
PHONES = ("m1q-36", "iphone16pro-18-3", "tokay-35")     # of a week whose settings name none, if this version can drive them
# The one place of the money limit. test_week.py names the texts that have to follow a change (docs/cloud-week.md, README.md).
# What a week costs follows from this limit and from the list of models, so without "new_models": true both are of the same commit.
LIMITS = {"normal": 36, "release": 55}
# Naming a weekly limit asks for both second jobs. These amounts at NEXT_PRICE include them.
NEXT_LIMITS = {"normal": 90, "release": 152}
# Second jobs left out of the default list, by the release measured beside the old one.
ASIDE = {"normal": ["qwen3.5-0.8b-own", "lfm3-1.7b-own"], "litert-lm": [], "llama.cpp": ["lfm3-1.7b-own"]}
FILE = "cloud-week.json"        # it may be missing: every setting has its default then
# Google's list, dollars a minute on a phone: https://cloud.google.com/products/developer-device-platform (read 2026-12-23: "April 2027")
PRICE, NEXT_PRICE, NEXT_FROM = 0.083, 0.2, calendar.timegm((2027, 4, 1, 0, 0, 0))
DEFAULTS = {
    "project": "", "bucket": "", "name": "week",
    "devices": [],
    "dollars_per_week": LIMITS, "days_between_runs": 7, "dollars_per_minute": None,
    "models": {"android": 6, "iphone": 4, "tokay-35": 4}, "new_releases": True, "new_models": False, "engines": [], "lists": {},
    "hook": "", "tell": "", "alive": "", "page_url": "",
    "subject": "litert-lm", "executorch": False, "gpu_memory": False, "first_look": False,
    "dollars_per_release": 5,
    "results": "cloud-week-results", THIS_MAC: {}, THIS_PHONE: PHONE_SETTINGS}
# The weekly lists are longer than the default week. The results and ./bench track give the same reasons.
NOT_MEASURED = {
    ("Pixel 9", "qwen3-0.6b"): ("Qwen3 0.6B", "the default week keeps room for Qwen3 1.7B on the Galaxy S26"),
    ("Pixel 9", "qwen3-1.7b"): ("Qwen3 1.7B", "the default week measures it only on the Galaxy S26"),
    ("iPhone 16 Pro", "qwen3-1.7b"): ("Qwen3 1.7B", "the default week measures it only on the Galaxy S26"),
}
LISTS = {"android": "matrices/ddp-weekly-v1.cells", "iphone": "matrices/ddp-iphone-weekly-v1.cells",
         THIS_MAC: "matrices/mac-weekly-v1.cells"}
LISTS[THIS_PHONE] = LISTS["android"]
FIRST_LISTS = {"android": "matrices/ddp-first-v1.cells", "iphone": "matrices/ddp-iphone-first-v1.cells"}
FIRST_LISTS[THIS_PHONE] = FIRST_LISTS["android"]
# a public repository keeps these two out of the file: its secrets reach the command as variables
FROM_ENV = {"project": "BENCH_CLOUD_PROJECT", "bucket": "BENCH_CLOUD_BUCKET"}
ASKED = "#executorch:"      # before a row that runs only with "executorch": true (scripts/model_list.py writes it)
LABEL = re.compile(r"[a-z0-9][a-z0-9._-]{0,40}")


def kind_of(device):
    """Which driver runs a device id."""
    if device in (THIS_MAC, THIS_PHONE):
        return device
    return "iphone" if device.startswith(("iphone", "ipad")) else "android"


def driven(device):
    """Has this version a driver for this kind of device?"""
    return os.path.isfile(os.path.join(HERE, f"{kind_of(device).replace('-', '_')}.py"))


DEFAULTS["devices"] = [d for d in PHONES if driven(d)]


def in_cloud(device):
    """A phone of the platform, billed by the minute; the others are computers of your own."""
    return kind_of(device) not in (THIS_MAC, THIS_PHONE)


def waits(path):
    """Has a list rows that run only with "executorch": true?"""
    with open(path) as fh:
        return ASKED in fh.read()


def price_of(s, now):
    """What a minute counts: the price of the settings, else the one that Google's list names for this day."""
    return s["dollars_per_minute"] or (NEXT_PRICE if now >= NEXT_FROM else PRICE)


def limit_of(s, release=False):
    """The most dollars a week may cost. A week that also measures a new release may have a limit of its own."""
    limit = s["dollars_per_week"]
    return limit["release" if release else "normal"] if isinstance(limit, dict) else limit


def who_pays(s, path, dry_run=False, env=os.environ):
    """The first line on a terminal: the project, the bucket and where each was read. A missing bucket is also named on this computer outside CI."""
    if dry_run and s["project"] == "your-project":
        return "Dry run. No Cloud project named yet"
    project, bucket = (f"{s[key]} ({name if env.get(name) else os.path.basename(path)})" for key, name in FROM_ENV.items())
    billed = "Dry run, nothing is billed. The run itself is billed" if dry_run else "A run that starts now is billed"
    return f"{billed} to Cloud project {project}. Files go through {bucket}."


def local_settings(settings, device, defaults):
    """Limits and local hours of a computer or phone that can measure over several nights."""
    given = settings.get(device) or {}
    unknown = sorted(set(given) - set(defaults))
    if unknown:
        raise ValueError(f"{device} has no setting {', '.join(unknown)}; there are {', '.join(defaults)}")
    out = {**defaults, **given}
    for key in ("start", "end_by"):
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(out[key])):
            raise ValueError(f"{device}: {key} is a time like 01:00, not {out[key]!r}")
    for key in ("disk_gb", "hours"):
        if not isinstance(out[key], (int, float)) or isinstance(out[key], bool) or out[key] <= 0:
            raise ValueError(f"{device}: {key} is a number above 0, not {out[key]!r}")
    if not isinstance(out["memory_share"], (int, float)) or not 0 < out["memory_share"] <= 1:
        raise ValueError(f"{device}: memory_share is a number like {defaults['memory_share']}, not {out['memory_share']!r}")
    return out


def end_time(limits, now, scheduled):
    """(the clock time after which no launch starts, or None when a scheduled run is outside its hours). A run by hand
    gets as long as a night has."""
    def at(text, day):
        hour, minute = map(int, text.split(":"))
        return day.replace(hour=hour, minute=minute, second=0, microsecond=0)
    day = datetime.datetime.fromtimestamp(now)
    start, end = at(limits["start"], day), at(limits["end_by"], day)
    if end <= start:
        if day < end:
            start -= datetime.timedelta(days=1)
        else:
            end += datetime.timedelta(days=1)
    if not scheduled:
        return now + (end - start).total_seconds()
    # launchd starts a job a few seconds after its minute, never before it
    return end.timestamp() if start <= day < end else None


def load(path, dry_run=False, env=os.environ, *, first=None):
    """The settings with the defaults filled in. A wrong key or value stops here with one line: nothing was billed.
    Without cloud-week.json every setting has its default, if the two variables name the project and the bucket; a file of
    another name has to be there. --dry-run shows the default list without any of them."""
    lacks = []
    try:
        with open(path) as fh:
            given = json.load(fh)
    except FileNotFoundError:
        if os.path.basename(path) != FILE:
            raise SystemExit(f"{path}: there is no such file")
        lacks, given = [name for name in FROM_ENV.values() if not env.get(name)], {}
    except ValueError as exc:
        raise SystemExit(f"{path}: not valid JSON: {exc}")
    if not isinstance(given, dict):
        raise SystemExit(f"{path}: one JSON object expected")
    given = {k: v for k, v in given.items() if not k.startswith("_")}
    if first == THIS_PHONE:
        given.update(devices=[THIS_PHONE], engines=[], new_releases=False, new_models=False, first_look=False)
    unknown = sorted(set(given) - set(DEFAULTS))
    if unknown:
        raise SystemExit(f"{path}: unknown setting {', '.join(unknown)} (known: {', '.join(DEFAULTS)})")
    s = {**DEFAULTS, **given}
    # A limit or count given explicitly is a request even when its value matches the default.
    s["default_models"] = "models" not in given
    s["default_week"] = not ({"devices", "models", "dollars_per_week", "engines"} & given.keys() or s["lists"])
    for key, name in FROM_ENV.items():
        s[key] = env.get(name) or s[key]
        if key == "bucket" and s[key] and "://" not in str(s[key]):
            s[key] = f"gs://{s[key]}"
        if dry_run and not s[key]:
            s[key] = {"project": "your-project", "bucket": "gs://your-bucket"}[key]

    def need(ok, key, what):
        if not ok:
            raise SystemExit(f"{path}: {key}: {what}")

    def number(v):
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    need(isinstance(s["devices"], list) and s["devices"] and all(isinstance(d, str) and d for d in s["devices"])
         and len(set(s["devices"])) == len(s["devices"]), "devices", "a list of different device ids")
    need(all(map(driven, s["devices"])), "devices", f"this version cannot measure on {', '.join(d for d in s['devices'] if not driven(d))}")
    limit = s["dollars_per_week"]
    need(all(number(v) and v >= 0 for v in (limit.values() if isinstance(limit, dict) else [limit]))
         and (not isinstance(limit, dict) or set(limit) == {"normal", "release"}), "dollars_per_week",
         f"a number, or {json.dumps(LIMITS)}: a week with a new release measures more")
    need(number(s["dollars_per_release"]) and s["dollars_per_release"] >= 0, "dollars_per_release", "a number")
    need(s["dollars_per_minute"] is None or number(s["dollars_per_minute"]) and s["dollars_per_minute"] > 0, "dollars_per_minute", "a number above 0")
    need(isinstance(s["days_between_runs"], int) and s["days_between_runs"] >= 1, "days_between_runs", "a whole number of days")
    for key, n in (s["models"] if isinstance(s["models"], dict) else {"": s["models"]}).items():
        need(isinstance(n, int) and not isinstance(n, bool) and n >= 1, "models",
             'how many models of the bench\'s own list a week takes, from its top: a number, or one for a kind of phone, {"android": 6}')
        need(not key or key in (*FIRST_LISTS, *DEFAULTS["models"], *s["devices"]), "models",
             f"{key} is no device of these settings and none of {', '.join(FIRST_LISTS)}")
    need(re.fullmatch(r"[a-z0-9]{1,16}", str(s["name"])) and s["name"] not in ("first", "release"), "name",
         "1 to 16 small letters and digits, not first or release")
    for key in ("hook", "tell", "alive"):
        need(isinstance(s[key], str), key, "a command as one string, empty for none")
    need(isinstance(s["subject"], str), "subject", "the runtime the page and the text speak of, empty for none")
    for key in ("new_releases", "new_models", "executorch", "gpu_memory", "first_look"):
        need(isinstance(s[key], bool), key, "true or false")
    need(isinstance(s["lists"], dict) and all(isinstance(v, str) and v for v in s["lists"].values()), "lists",
         f"an object: a device id or one of {', '.join(LISTS)}, and a cells file")
    need(isinstance(s[THIS_MAC], dict), THIS_MAC, "an object")
    need(isinstance(s[THIS_PHONE], dict), THIS_PHONE, "an object")
    try:
        s[THIS_PHONE] = local_settings(s, THIS_PHONE, PHONE_SETTINGS)
    except ValueError as exc:
        raise SystemExit(f"{path}: {exc}")
    need(isinstance(s[THIS_PHONE]["serial"], str), "this-phone.serial", "a serial number as a string")
    need(s["new_releases"] or not s["first_look"], "first_look", "needs new_releases")
    need(isinstance(s["engines"], list), "engines", "a list of builds")
    for e in s["engines"]:
        need(isinstance(e, dict) and set(e) == {"label", "archive", "sha256"} and LABEL.fullmatch(str(e["label"]))
             and re.fullmatch(r"[0-9a-f]{64}", str(e["sha256"])) and str(e["archive"]).startswith("gs://"), "engines",
             '{"label": "main-0a1b2c3", "archive": "gs://<bucket>/<file>.tar.gz", "sha256": "<64 digits>"}')
    need(not s["engines"] or any(kind_of(d) == "android" for d in s["devices"]), "engines",
         "a build of your own runs on Android phones alone, and devices names none")
    labels = [e["label"] for e in s["engines"]]
    need(len(set(labels)) == len(labels), "engines", f"two builds are called {next((x for x in labels if labels.count(x) > 1), '')}: the page has one "
         "column for a label, so give each its own")
    need(len({e["sha256"] for e in s["engines"]}) == len(labels), "engines", "two builds have the same archive: one of them is enough")
    if THIS_MAC in s["devices"]:
        s["mac_first_look"] = s["new_releases"] and given.get("first_look", True)
    s["cloud"] = any(in_cloud(d) for d in s["devices"])
    if s["cloud"]:
        def cloud_value(key, valid, what):
            name = FROM_ENV[key]
            if not valid and name not in lacks:
                if env.get(name):
                    raise SystemExit(f"{name}: {what}")
                raise SystemExit(f"{path}: {key}: {what}, here or in ${name}")

        cloud_value("project", re.fullmatch(r"([a-z0-9.-]+:)?[a-z][a-z0-9-]{4,28}[a-z0-9]", str(s["project"])), "the id of a Cloud project")
        cloud_value("bucket", str(s["bucket"]).startswith("gs://"), "the bucket's name, with or without gs:// in front")
        if lacks and not dry_run:
            raise SystemExit(f"{' and '.join(lacks)} {'is' if len(lacks) == 1 else 'are'} not set, and there is no {path}. Set the Cloud project "
                             f"and its bucket (the bucket's name, with or without gs:// in front): export {' '.join(f'{name}=…' for name in lacks)}, or copy cloud-week.example.json to {path}")
        s["bucket"] = s["bucket"].rstrip("/")
    s["folder"] = os.path.dirname(os.path.abspath(path))
    s["results"] = os.path.join(s["folder"], os.path.expanduser(s["results"]))
    return s


def models_of(s, device):
    """How many models of the bench's own list this device measures in a week: one number for all, or that of its id or its kind.
    What the setting does not name keeps its default, but its number for a kind holds for every phone of that kind."""
    n = s["models"]
    if not isinstance(n, dict):
        return n
    return next(given[key] for given in (n, s.get("model_defaults", DEFAULTS["models"])) for key in (device, "android" if device == THIS_PHONE else kind_of(device)) if key in given)


def list_of(s, device, first=False):
    """The cells file of a device: the settings' own for this id or for its kind, else the one of this repository."""
    kind = kind_of(device)
    value = FIRST_LISTS.get(kind, "") if first else s["lists"].get(device) or s["lists"].get("android" if device == THIS_PHONE else kind) or LISTS[kind]
    beside = os.path.join(s["folder"], os.path.expanduser(value))
    return beside if os.path.isfile(beside) else os.path.join(ROOT, value)
