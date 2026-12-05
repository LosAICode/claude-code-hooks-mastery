#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "python-dotenv",
# ]
# ///

"""
Status Line v6 - Context Window Usage
Display: [Model] # [###---] | 92.4k / 300.0k (30.8%) | ~207.6k left | session_id | next: <prompt> · N proofs owed · deploy HH:MM OK
Visual progress indicator with percentage and session ID; the next: segment (CC56) reads <tracker>/next.json only
(written by command_center.py), never git and never command_center itself, so a render stays fast.
"""

import json
import os
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass  # dotenv is optional


# ANSI color codes
CYAN = "\033[36m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
RED = "\033[31m"
BRIGHT_WHITE = "\033[97m"
DIM = "\033[90m"
BLUE = "\033[34m"
MAGENTA = "\033[35m"
RESET = "\033[0m"


def get_usage_color(percentage):
    """Get color based on usage percentage."""
    if percentage < 50:
        return GREEN
    elif percentage < 75:
        return YELLOW
    elif percentage < 90:
        return RED
    else:
        return "\033[91m"  # Bright red for critical


def create_progress_bar(percentage, width=15):
    """Create a visual progress bar."""
    filled = int((percentage / 100) * width)
    empty = width - filled

    color = get_usage_color(percentage)

    # Use block characters for the bar
    bar = f"{color}{'#' * filled}{DIM}{'-' * empty}{RESET}"
    return f"[{bar}]"


def format_tokens(tokens):
    """Format token count in human-readable format."""
    if tokens is None:
        return "0"
    if tokens < 1000:
        return str(int(tokens))
    elif tokens < 1000000:
        return f"{tokens / 1000:.1f}k"
    else:
        return f"{tokens / 1000000:.2f}M"


NEXT_STALE_S = 30 * 60
NEXT_NAME_MAX = 40
WINDOW_WORD = {"wait": "WAIT", "failed": "FAILED"}


def next_segment(now=None):
    """CC56: ``next: <prompt> · N proofs owed · deploy HH:MM OK|WAIT|FAILED [· night N red]`` from next.json;
    ``next: stale`` when it is over 30 min old; "" when there is none or it cannot be read."""
    now = time.time() if now is None else now
    path = Path(os.environ.get("SESSION_TRACKER_DIR") or Path.home() / ".claude" / "session-tracker") / "next.json"
    try:
        data = json.loads(path.read_text())
        try:
            at = datetime.fromisoformat(str(data.get("updated"))).timestamp()
        except ValueError:
            at = path.stat().st_mtime
    except (OSError, ValueError, AttributeError):
        return ""
    if now - at > NEXT_STALE_S:
        return f"{DIM}next: stale{RESET}"
    name = Path(str(data.get("next"))).stem if data.get("next") else "nothing to claim"
    if len(name) > NEXT_NAME_MAX:
        name = name[: NEXT_NAME_MAX - 1] + "…"
    parts = [f"next: {name}", f"{data.get('proofs_owed', 0)} proofs owed"]
    deploy = data.get("deploy") or {}
    last = deploy.get("last") or {}
    word = WINDOW_WORD.get(str(last.get("result")), "OK")
    parts.append(f"deploy {deploy['next']} {word}" if deploy.get("next") else "deploy windows off")
    red = (data.get("night") or {}).get("new_failures")
    if red:
        parts.append(f"night {red} red")
    color = YELLOW if word != "OK" or red else GREEN
    return f"{color}{' · '.join(parts)}{RESET}"


def host_segment():
    """CC110: ``laptop`` on the laptop, else nothing (the server's line stays as it was; doctor reports a bad marker)."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "scripts"))
        import host_role

        return "laptop" if host_role.host_role() == "laptop" else ""
    except Exception:  # noqa: BLE001 - the status line never breaks
        return ""
    finally:
        sys.path.pop(0)


def compact_window():
    """autoCompactWindow from the first settings file that sets it: project local, project, user. None if unset."""
    proj = Path(os.environ.get("CLAUDE_PROJECT_DIR") or ".")
    for path in (proj / ".claude" / "settings.local.json", proj / ".claude" / "settings.json",
                 Path.home() / ".claude" / "settings.json"):
        try:
            value = json.loads(path.read_text()).get("autoCompactWindow")
            if value:
                return int(value)
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    return None


def save_meter(input_data, now=None):
    """CC92: keep Anthropic's own weekly figure in <tracker>/plan-meter.json for usage_cache.py. An idle session holds
    an old figure, so an earlier week or a lower percentage never replaces what is there. Never raises."""
    tmp = None
    try:
        week = input_data["rate_limits"]["seven_day"]
        pct, resets = float(week["used_percentage"]), float(week["resets_at"])
        path = Path(os.environ.get("SESSION_TRACKER_DIR") or Path.home() / ".claude" / "session-tracker") / "plan-meter.json"
        try:
            old = json.loads(path.read_text())
            if (float(old["resets_at"]), float(old["pct"])) > (resets, pct):
                return
        except (OSError, ValueError, KeyError, TypeError):
            pass
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".plan-meter.")
        with os.fdopen(fd, "w") as f:
            json.dump({"pct": pct, "resets_at": resets, "at": time.time() if now is None else now}, f)
        os.replace(tmp, path)
    except Exception:
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)


def generate_status_line(input_data, now=None):
    """Generate the context window usage status line."""
    # Get model name
    model_info = input_data.get("model", {})
    model_name = model_info.get("display_name", "Claude")

    # Get session ID
    session_id = input_data.get("session_id", "") or "--------"

    # Context in tokens from the last call, against where it compacts (2026-12-04: Claude Code's used_percentage is
    # measured against autoCompactWindow, so multiplying it by the 1M window said "~700k left" with ~208k left)
    context_data = input_data.get("context_window", {}) or {}
    context_window_size = context_data.get("context_window_size", 200000) or 200000
    limit = min(context_window_size, compact_window() or context_window_size)
    usage = context_data.get("current_usage") or {}
    used_tokens = sum(usage.get(k, 0) or 0 for k in
                      ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    used_percentage = used_tokens * 100 / limit
    remaining_tokens = max(limit - used_tokens, 0)

    # Get color for percentage display
    usage_color = get_usage_color(used_percentage)

    # Build status line
    parts = []

    host = host_segment()  # CC110: only on the laptop
    if host:
        parts.append(f"{YELLOW}{host}{RESET}")

    # Model name in cyan
    parts.append(f"{CYAN}[{model_name}]{RESET}")

    # Progress bar with hash indicator
    progress_bar = create_progress_bar(used_percentage)
    parts.append(f"{MAGENTA}#{RESET} {progress_bar}")

    # Tokens used of the compaction limit, and the percentage
    parts.append(f"{usage_color}{format_tokens(used_tokens)} / {format_tokens(limit)} ({used_percentage:.1f}%){RESET}")

    # Tokens left
    tokens_left_str = format_tokens(remaining_tokens)
    parts.append(f"{BLUE}~{tokens_left_str} left{RESET}")

    # Session ID (rightmost)
    parts.append(f"{DIM}{session_id}{RESET}")

    nxt = next_segment(now)  # CC56: the live "what's next" (0 tokens: Claude never reads the status line)
    if nxt:
        parts.append(nxt)

    return " | ".join(parts)


def main():
    try:
        # Read JSON input from stdin
        input_data = json.loads(sys.stdin.read())

        save_meter(input_data)

        # Generate status line
        status_line = generate_status_line(input_data)

        # Output the status line
        print(status_line)

        # Success
        sys.exit(0)

    except json.JSONDecodeError:
        # Handle JSON decode errors gracefully
        print(f"{RED}[Claude] # Error: Invalid JSON{RESET}")
        sys.exit(0)
    except Exception as e:
        # Handle any other errors gracefully
        print(f"{RED}[Claude] # Error: {str(e)}{RESET}")
        sys.exit(0)


if __name__ == "__main__":
    main()
