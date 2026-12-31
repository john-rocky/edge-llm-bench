"""One JSON value per invocation. See NOTES.md for the argument forms."""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

if __package__:
    from . import plan
else:
    import plan


def _object(arg):
    data = json.loads(sys.stdin.read() if arg == "-" else arg)
    if not isinstance(data, dict):
        raise ValueError("expected a JSON object")
    return data


def main(args):
    try:
        cmd, arg, *rest = args
        if cmd == "state" and not rest:
            result = plan.state(arg)
        elif cmd in ("owed", "again"):
            tries = 2
            if rest[:1] == ["--tries"]:
                tries = int(rest[1])
                if tries < 1:
                    raise ValueError("expected a positive try limit")
                rest = rest[2:]
            cannot = []
            while cmd == "again" and rest[:1] == ["--cannot"]:
                cannot.append(rest[1])
                rest = rest[2:]
            if arg == "-" or arg.lstrip().startswith("{"):
                wanted = _object(arg)
            else:
                path = Path(arg)
                if path.is_dir():
                    path /= "plan.json"
                try:
                    wanted = json.loads(path.read_bytes())
                except Exception as exc:
                    print(json.dumps({"error": str(exc)}))
                    return 0
            result = plan.owed(wanted, rest, tries) if cmd == "owed" else plan.again(wanted, rest, tries, cannot)
        elif cmd in ("make", "began", "ended", "left-out", "closed") and len(rest) == 1:
            obj = _object(rest[0])
            if cmd == "make":
                plan._validate(obj)
                result = plan.make(arg, obj)
            else:
                if obj.setdefault("what", cmd) != cmd:
                    raise ValueError("conflicting event name")
                obj.setdefault("at", datetime.now(timezone.utc).isoformat())
                plan._event(obj)
                result = plan.append(arg, obj)
        else:
            raise ValueError("expected state DIR, owed|again PLAN [--tries N] [again: --cannot ROW]... [DIR ...] or a write DIR JSON")
        print(json.dumps(result, allow_nan=False))
        return 0
    except Exception as exc:
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}))
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
