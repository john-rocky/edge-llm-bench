"""The files that travel with a cloud phone's records."""
import re

LEFT_OUT = re.compile(r"^ddp-raw(?:/|$)|(^|/)(execution-[^/]+/logcat\.txt|system\.log|[^/]*\.ips(?:\.\w+)?|\.DS_Store|\._[^/]*)$")


def member(info):
    """Keep the per-run logs and session outputs that the import reads."""
    if (info.isdir() or info.isfile()) and not LEFT_OUT.search(info.name.partition("/")[2]):
        return info
