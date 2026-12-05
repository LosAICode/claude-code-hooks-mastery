#!/usr/bin/env python3
"""CC110 (2026-12-05): which box is this, the server or the laptop? The laptop (WSL2) uses the server's paths, so one
marker file tells them apart: ``/etc/neurogen-host`` (``NEUROGEN_HOST_FILE`` overrides) holds ``server`` or ``laptop``.
A missing file is ``server``, so production behaves as it always has. Production-only entry points call
``require_server`` first: on a laptop it prints the host line and exits 4.

    host_role.py                  print the role
    host_role.py require <what>   exit 4 with the host line on a laptop (2 on a bad marker), else 0 (shell callers)
"""
import os
import sys

DEFAULT_MARKER = "/etc/neurogen-host"
ROLES = ("server", "laptop")
REFUSED_RC = 4


def marker_path():
    return os.environ.get("NEUROGEN_HOST_FILE") or DEFAULT_MARKER


def host_role():
    """``server`` or ``laptop``; a missing marker is ``server``. Anything else raises, naming the file."""
    path = marker_path()
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read().strip()
    except FileNotFoundError:
        return "server"
    if text not in ROLES:
        raise ValueError(f"{path}: host role must be 'server' or 'laptop', not {text!r}")
    return text


def refusal(what):
    """The host line when ``what`` may not run here, else None (in-process callers return REFUSED_RC themselves)."""
    return f"host: laptop: {what} runs on the server only" if host_role() == "laptop" else None


def require_server(what):
    line = refusal(what)
    if line:
        print(line, file=sys.stderr)
        sys.exit(REFUSED_RC)


def main(argv):
    try:
        if argv[:1] == ["require"] and len(argv) == 2:
            require_server(argv[1])
            return 0
        if not argv:
            print(host_role())
            return 0
    except ValueError as e:
        print(f"host: {e}", file=sys.stderr)
        return 2
    print("usage: host_role.py [require <what>]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
