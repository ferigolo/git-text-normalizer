import os
import sys

COLORS = {"info": "36", "success": "32", "warning": "33", "error": "31"}


def log(message, level="info"):
    stream = sys.stderr if level in {"warning", "error"} else sys.stdout
    if stream.isatty() and os.environ.get("TERM") != "dumb" and not os.environ.get("NO_COLOR"):
        message = f"\033[{COLORS[level]}m{message}\033[0m"
    print(message, file=stream, flush=True)
