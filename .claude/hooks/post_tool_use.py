#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.8"
# ///

import json
import os
import sys
from pathlib import Path

try:
    sys.path.insert(0, str(Path(__file__).parent / "utils"))
    from session_tracker import track
except Exception:  # the session tracker must never break this hook
    def track(event, payload):
        return None

try:  # CC138: the session feed (scripts/session_feed.py) must never break this hook either
    _scripts = str(Path(__file__).resolve().parent.parent.parent / "scripts")
    if _scripts not in sys.path:
        sys.path.append(_scripts)
    from session_feed import write_for as feed_write
except Exception:
    def feed_write(payload):
        return None

def main():
    try:
        # Read JSON input from stdin
        input_data = json.load(sys.stdin)
        track("PostToolUse", input_data)
        feed_write(input_data)
        
        # Ensure log directory exists
        log_dir = Path.cwd() / 'logs'
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / 'post_tool_use.json'
        
        # Read existing log data or initialize empty list
        if log_path.exists():
            with open(log_path, 'r') as f:
                try:
                    log_data = json.load(f)
                except (json.JSONDecodeError, ValueError):
                    log_data = []
        else:
            log_data = []
        
        # Append new data
        log_data.append(input_data)
        
        # Write back to file with formatting
        with open(log_path, 'w') as f:
            json.dump(log_data, f, indent=2)
        
        sys.exit(0)
        
    except json.JSONDecodeError:
        # Handle JSON decode errors gracefully
        sys.exit(0)
    except Exception:
        # Exit cleanly on any other error
        sys.exit(0)

if __name__ == '__main__':
    main()