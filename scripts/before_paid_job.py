"""Ask this computer's command before sending a job to a lab phone."""
import os
from pathlib import Path
import subprocess
import time

import device_ids

TIMEOUT = 30


def command():
    path = Path(device_ids.path()).parent / "before-paid-job"
    try:
        path.lstat()    # a broken link is a command that cannot run
    except FileNotFoundError:
        return None
    except OSError:
        pass            # let the attempt to run it say why
    return path.absolute()


def dry_run():
    if command():
        print("before-paid-job is installed and will be asked before each paid job.")


def price():
    from cloud_week import settings

    rate = settings.price_of(settings.DEFAULTS, time.time())
    if not rate:
        rate = max(settings.PRICE, settings.NEXT_PRICE)
        print(f"No price for this phone, using the highest known price of {rate:g} dollars a minute.")
    return rate


def ask(name, minutes, rate=None):
    """Return one line on refusal, otherwise an empty string."""
    path = command()
    if not path:
        return ""
    amount = minutes * (price() if rate is None else rate)
    try:
        result = subprocess.run([str(path), f"{amount:.2f}", name], timeout=TIMEOUT,
                                env={"HOME": str(Path.home()), "PATH": os.defpath},
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        output = result.stdout
        why = f"exit {result.returncode}" if result.returncode else ""
    except subprocess.TimeoutExpired as exc:
        output, why = exc.output or b"", f"timed out after {TIMEOUT} seconds"
    except OSError as exc:
        output, why = b"", f"cannot run: {exc.strerror}"
    lines = output.decode(errors="replace").splitlines()
    first = ": " + lines.pop(0) if why and lines else ""
    for line in lines:
        print(line, flush=True)
    return f"not sent: before-paid-job said no ({why}){first}" if why else ""
