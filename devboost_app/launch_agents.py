"""Install and suspend DevBoost's per-user launchd jobs."""

import os
import plistlib
import subprocess
import tempfile


def _launchctl(*args, missing_ok=False):
    result = subprocess.run(["launchctl", *args], capture_output=True, text=True)
    if result.returncode == 0:
        return True
    if missing_ok and result.returncode == 113:
        return False
    detail = (result.stderr or result.stdout or "").strip()
    raise OSError(f"launchctl {args[0]} failed ({result.returncode}): {detail}")


def _is_registered(label):
    return _launchctl("print", f"gui/{os.getuid()}/{label}", missing_ok=True)


def suspend(path, label):
    if _is_registered(label):
        _launchctl("unload", "-w", path)


def reconcile(path, desired):
    try:
        with open(path, "rb") as stream:
            current = plistlib.load(stream)
    except (FileNotFoundError, plistlib.InvalidFileException, ValueError):
        current = None

    label = desired["Label"]
    registered = _is_registered(label)
    if registered and current == desired:
        return
    if registered:
        _launchctl("unload", "-w", path)
    if current != desired:
        fd, temporary = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".devboost-")
        try:
            with os.fdopen(fd, "wb") as stream:
                plistlib.dump(desired, stream)
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
    _launchctl("load", "-w", path)
