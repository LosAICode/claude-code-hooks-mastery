#!/usr/bin/env python3
"""Where Claude Code tokens go: context size per call, long sessions, subagents, big reads.

Read-only. Scans the session transcripts under ~/.claude/projects and prints the numbers that drive cost:
every API call re-sends the whole context, so cache reads = context size x number of calls.

    python3 scripts/token_usage_report.py [--days 7] [--top 10]
    python3 scripts/token_usage_report.py --week [2026-11-01] [--json]   # CC25: one plan week's digest

CC25: every call counts on its OWN timestamp, so a session that started before the window counts only its calls
inside it; a call is de-duplicated on ``(message.id, requestId)`` across all files. Cost by model comes from the
CC23 usage cache (ccusage), never from re-pricing here.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

PROJECTS = Path.home() / ".claude" / "projects"
LONG_CONTEXT = 300_000
VERY_LONG_CONTEXT = 400_000
BIG_RESULT_CHARS = 40_000  # ~10k tokens


@dataclass
class Session:
    path: Path
    subagent: bool
    calls: int = 0
    cache_read: int = 0
    cache_create: int = 0
    output: int = 0
    max_context: int = 0
    first_context: int = 0
    context_sum: int = 0
    over_300: int = 0
    over_400: int = 0
    output_by_model: Counter[str] = field(default_factory=Counter)


def call_time(entry: dict[str, Any]) -> float | None:
    """The call's own ``timestamp`` (ISO, usually UTC ``Z``) as epoch seconds; None when missing or unparsable."""
    text = entry.get("timestamp")
    if not isinstance(text, str):
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def scan(
    path: Path,
    reads: Counter[str],
    result_chars: Counter[str],
    big_results: Counter[str],
    window: tuple[float, float] | None = None,
    seen: set[tuple[Any, Any]] | None = None,
) -> Session:
    """Usage of one transcript. With ``window=(lo, hi)`` a call counts only when its own timestamp is in
    ``[lo, hi)``; ``seen`` (shared across files) drops a repeated ``(message.id, requestId)``."""
    session = Session(
        path, subagent="subagents" in path.parts or path.name.startswith("agent-")
    )
    seen = set() if seen is None else seen
    tool_names: dict[str, str] = {}
    with path.open(errors="ignore") as fh:
        for line in fh:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            message = entry.get("message")
            if not isinstance(message, dict):
                continue
            content = message.get("content")
            if window is not None:
                when = call_time(entry)
                if when is None or not window[0] <= when < window[1]:
                    continue  # outside the window: neither its usage nor its tool traffic counts
            if entry.get("type") == "assistant":
                usage = message.get("usage")
                key = (message.get("id"), entry.get("requestId"))
                if isinstance(usage, dict) and key not in seen:
                    seen.add(key)
                    context = (
                        usage.get("input_tokens", 0)
                        + usage.get("cache_read_input_tokens", 0)
                        + usage.get("cache_creation_input_tokens", 0)
                    )
                    session.calls += 1
                    session.cache_read += usage.get("cache_read_input_tokens", 0)
                    session.cache_create += usage.get("cache_creation_input_tokens", 0)
                    session.output += usage.get("output_tokens", 0)
                    session.output_by_model[str(message.get("model") or "?")] += usage.get("output_tokens", 0)
                    session.max_context = max(session.max_context, context)
                    session.first_context = session.first_context or context
                    session.context_sum += context
                    session.over_300 += context > LONG_CONTEXT
                    session.over_400 += context > VERY_LONG_CONTEXT
                for block in content if isinstance(content, list) else []:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        tool_names[block.get("id", "")] = block.get("name", "?")
                        tool_input = block.get("input") or {}
                        if (
                            block.get("name") == "Read"
                            and "offset" not in tool_input
                            and "limit" not in tool_input
                        ):
                            reads[str(tool_input.get("file_path", ""))] += 1
            elif entry.get("type") == "user" and isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        name = tool_names.get(block.get("tool_use_id", ""), "?")
                        size = len(json.dumps(block.get("content")))
                        result_chars[name] += size
                        if size > BIG_RESULT_CHARS:
                            big_results[name] += 1
    return session


def scan_all(
    root: Path, window: tuple[float, float]
) -> tuple[list[Session], Counter[str], Counter[str], Counter[str]]:
    """Every ``*.jsonl`` under ``root`` (subagents included) with a call in ``window``. A file last modified
    before the window opened cannot hold a call inside it, so it is skipped unread."""
    reads: Counter[str] = Counter()
    result_chars: Counter[str] = Counter()
    big_results: Counter[str] = Counter()
    seen: set[tuple[Any, Any]] = set()
    sessions = []
    for p in sorted(root.rglob("*.jsonl")):
        try:
            if p.stat().st_mtime < window[0]:
                continue
        except OSError:
            continue
        s = scan(p, reads, result_chars, big_results, window, seen)
        if s.calls:
            sessions.append(s)
    return sessions, reads, result_chars, big_results


def week_window(start: datetime) -> tuple[float, float]:
    """The week's first moment to the same local time 7 days on (DST-safe: both ends are local times)."""
    return start.timestamp(), (start + timedelta(days=7)).timestamp()


def digest(
    sessions: list[Session],
    week_start: str,
    cache: dict[str, Any] | None,
    dollars_per_percent: float,
    generated: str | None = None,
) -> dict[str, Any]:
    """CC25: one plan week in numbers. Cost by model comes from the CC23 cache's ``days`` for this week's dates;
    a cache from another week gives ``cost: None`` (the cache holds the current plan week only)."""
    calls = sum(s.calls for s in sessions)
    cache_read = sum(s.cache_read for s in sessions)
    output = sum(s.output for s in sessions)
    out_by_model: Counter[str] = Counter()
    for s in sessions:
        out_by_model.update(s.output_by_model)
    first = datetime.strptime(week_start, "%Y-%m-%d")
    dates = {(first + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(8)}  # CC92: the last day up to its hour
    cost_by_model: dict[str, float] | None = None
    if cache and cache.get("week_start") == week_start:
        cost_by_model = {}
        for d in cache.get("days") or []:
            if str(d.get("date")) in dates:
                for model, c in (d.get("models") or {}).items():
                    cost_by_model[model] = cost_by_model.get(model, 0.0) + float(c or 0)
    cost = round(sum(cost_by_model.values()), 2) if cost_by_model is not None else None
    helper_read = sum(s.cache_read for s in sessions if s.subagent)
    return {
        "week_start": week_start,
        "generated": generated or datetime.now().astimezone().isoformat(timespec="seconds"),
        "calls": calls,
        "sessions": len(sessions),
        "main_sessions": sum(not s.subagent for s in sessions),
        "helper_sessions": sum(s.subagent for s in sessions),
        "avg_context": round(sum(s.context_sum for s in sessions) / calls) if calls else 0,
        "max_context": max((s.max_context for s in sessions), default=0),
        "pct_calls_over_300k": round(100 * sum(s.over_300 for s in sessions) / calls, 2) if calls else 0.0,
        "pct_calls_over_400k": round(100 * sum(s.over_400 for s in sessions) / calls, 2) if calls else 0.0,
        "sessions_past_300k": sum(s.max_context > LONG_CONTEXT for s in sessions),
        "helper_share_of_cache_reads": round(100 * helper_read / cache_read, 1) if cache_read else 0.0,
        "cache_read": cache_read,
        "output": output,
        "output_by_model": dict(out_by_model.most_common()),
        "cache_reads_per_output_token": round(cache_read / output, 1) if output else None,
        "cost": cost,
        "cost_by_model": None if cost_by_model is None
        else {m: round(c, 2) for m, c in sorted(cost_by_model.items(), key=lambda mc: -mc[1])},
        "dollars_per_1m_output": round(cost / (output / 1e6), 2) if cost is not None and output else None,
        "dollars_per_percent": dollars_per_percent,
        "plan_pct": round(cost / dollars_per_percent, 1) if cost is not None and dollars_per_percent else None,
    }


def render_digest(d: dict[str, Any]) -> str:
    """The digest as text: what ``--week`` prints and the refresher writes next to the JSON."""
    lines = [
        f"Plan week of {d['week_start']} (each call on its own timestamp) · as of {d['generated']}",
        f"  calls               {d['calls']:,}",
        f"  context per call    avg {d['avg_context'] / 1e3:.0f}k · largest {d['max_context'] / 1e3:.0f}k",
        f"  calls over 300k     {d['pct_calls_over_300k']:.1f}% · over 400k {d['pct_calls_over_400k']:.1f}%",
        f"  sessions past 300k  {d['sessions_past_300k']} of {d['sessions']} "
        f"({d['main_sessions']} main, {d['helper_sessions']} helper agents)",
        f"  helper-agent share of cache reads  {d['helper_share_of_cache_reads']:.0f}%",
        f"  cache read {d['cache_read'] / 1e9:.2f}B · output {d['output'] / 1e6:.1f}M"
        + (f" · {d['cache_reads_per_output_token']:,.0f} cache reads per output token"
           if d["cache_reads_per_output_token"] is not None else ""),
        "  output by model",
    ]
    lines += [f"    {m:28s} {n / 1e6:6.2f}M" for m, n in d["output_by_model"].items() if n]
    if d["cost"] is None:
        lines.append("  cost: not in the usage cache (current plan week only)")
    else:
        lines.append(f"  cost ${d['cost']:,.0f} ≈ {d['plan_pct']:.0f}% of the plan week "
                     f"(${d['dollars_per_percent']:g} per 1%)"
                     + (f" · ${d['dollars_per_1m_output']:,.0f} per 1M output"
                        if d["dollars_per_1m_output"] is not None else ""))
        lines += [f"    {m:28s} ${c:,.2f}" for m, c in d["cost_by_model"].items()]
    if d.get("filed"):
        lines.append(render_filed(d["filed"]))
    return "\n".join(lines)


FILED_KINDS = ("filed", "accepted", "merged", "dropped")


def filed_counts(rows: list[dict[str, Any]], log: str, lo: float, hi: float) -> dict[str, list[str]]:
    """CC78: the prompts sessions filed this week, and what the owner did with them. ``rows``: every prompt's {ref,
    name, filed_by, stages}; ``log``: the week's ``git log --name-status --format=%x00%s`` (a filed prompt's first
    commit adds its file; an Accept has its own subject). Merged and dropped go by the prompt's ``stages`` time."""
    added = {line.rsplit("/", 1)[-1] for line in log.splitlines() if line.startswith("A\t")}
    subjects = {part.split("\n", 1)[0] for part in log.split("\0")}

    def reached(r: dict[str, Any], status: str) -> bool:
        try:
            return lo <= datetime.fromisoformat(str((r.get("stages") or {}).get(status))).timestamp() < hi
        except ValueError:
            return False

    mine = [r for r in rows if r.get("filed_by")]
    return {"filed": [r["ref"] for r in mine if r["name"] in added],
            "accepted": [r["ref"] for r in mine if f"docs(prompts): {r['ref']} accepted by the owner" in subjects],
            "merged": [r["ref"] for r in mine if r["status"] == "superseded" and reached(r, "superseded")],
            "dropped": [r["ref"] for r in mine if r["status"] == "skipped" and reached(r, "skipped")]}


def render_filed(got: dict[str, list[str]]) -> str:
    return "  prompts sessions filed  " + " · ".join(
        f"{len(got[k])} {k}" + (f" ({', '.join(got[k])})" if got[k] else "") for k in FILED_KINDS)


def filed_week(lo: float, hi: float) -> dict[str, list[str]] | None:
    """``filed_counts`` of the tracker config's prompts; None when they or git cannot be read."""
    import subprocess

    try:
        import prompt_center as pc
        from session_tracker import load_config

        cfg = load_config()
        spec = pc.prompts_cfg(cfg)
        rows = [{"ref": f"{p.module}/{p.id or p.name}", "name": p.path.name, "filed_by": p.meta.get("filed_by"),
                 "status": p.status, "stages": p.meta.get("stages") if isinstance(p.meta.get("stages"), dict) else {}}
                for p in pc.scan(cfg)]
        r = subprocess.run(["git", "-C", str(spec["repo"]), "log", "-M", "--name-status", "--format=%x00%s",
                            f"--since=@{int(lo)}", f"--until=@{int(hi)}", "--", str(spec["root"])],
                           capture_output=True, text=True, timeout=60, check=True)
    except Exception:  # noqa: BLE001 - the digest never fails for this line
        return None
    return filed_counts(rows, r.stdout, lo, hi)


def week_digest(
    ucfg: dict[str, Any], start: datetime, cache: dict[str, Any] | None, root: Path | None = None
) -> dict[str, Any]:
    """The digest of the plan week that begins at ``start`` (local time), scanned from ``root``."""
    root = root or Path(str(ucfg.get("projects_dir") or PROJECTS)).expanduser()
    sessions = scan_all(root, week_window(start))[0]
    return digest(sessions, start.strftime("%Y-%m-%d"), cache, float(ucfg.get("dollars_per_percent") or 21.4))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--top", type=int, default=10)
    parser.add_argument("--week", nargs="?", const="", metavar="SUNDAY",
                        help="one plan week's digest (YYYY-MM-DD of its first day; no value = the current week)")
    parser.add_argument("--json", action="store_true", help="with --week: the digest as JSON")
    parser.add_argument("--projects", help=argparse.SUPPRESS)  # tests
    args = parser.parse_args(argv)
    root = Path(args.projects) if args.projects else PROJECTS

    if args.week is not None:
        import usage_cache as uc

        try:
            ucfg = dict(uc.usage_cfg() or {})
        except Exception:  # no tracker config: the defaults
            ucfg = {}
        starts, hour = uc.week_cfg(ucfg)
        if args.week:
            try:
                start = datetime.strptime(args.week, "%Y-%m-%d").replace(hour=hour)
            except ValueError:
                print(f"--week wants YYYY-MM-DD, got {args.week!r}", file=sys.stderr)
                return 2
            if uc.week_start(start.timestamp() + 43200, starts, hour) != start:
                print(f"--week {args.week} is not the first day of a plan week ({starts})", file=sys.stderr)
                return 2
        else:
            start = uc.week_start(time.time(), starts, hour)
        cache = uc.load(str(ucfg.get("cache") or uc.DEFAULT_CACHE))
        d = week_digest(ucfg, start, cache, root)
        filed = filed_week(*week_window(start))  # CC78
        if filed is not None:
            d["filed"] = filed
        print(json.dumps(d, indent=1) if args.json else render_digest(d))
        return 0

    sessions, reads, result_chars, big_results = scan_all(root, (time.time() - args.days * 86400, float("inf")))
    if not sessions:
        print(
            f"No transcripts with usage in the last {args.days} days under {root}"
        )
        return 0

    total_read = sum(s.cache_read for s in sessions)
    total_calls = sum(s.calls for s in sessions)
    subagents = [s for s in sessions if s.subagent]
    long_ones = [s for s in sessions if s.max_context > LONG_CONTEXT]
    firsts = sorted(s.first_context for s in sessions if not s.subagent)

    print(
        f"Last {args.days} days: {len(sessions)} sessions ({len(subagents)} subagents), {total_calls:,} API calls"
    )
    print(
        f"  cache read     {total_read / 1e9:6.2f}B   avg context/call {total_read / total_calls / 1e3:5.0f}k"
    )
    print(f"  cache create   {sum(s.cache_create for s in sessions) / 1e6:6.0f}M")
    print(f"  output         {sum(s.output for s in sessions) / 1e6:6.1f}M")
    print(
        f"  subagent share of reads  {sum(s.cache_read for s in subagents) / total_read:4.0%}"
    )
    print(
        f"  sessions past {LONG_CONTEXT // 1000}k context: {len(long_ones)}, "
        f"{sum(s.cache_read for s in long_ones) / total_read:4.0%} of reads"
    )
    if firsts:
        print(
            f"  base context (first call, median main session) {firsts[len(firsts) // 2] / 1e3:.0f}k"
        )

    print(f"\nTop {args.top} sessions by cache read:")
    for s in sorted(sessions, key=lambda s: s.cache_read, reverse=True)[: args.top]:
        kind = "sub " if s.subagent else "main"
        print(
            f"  {s.cache_read / 1e6:7.0f}M  {s.calls:5d} calls  max {s.max_context / 1e3:4.0f}k  {kind} {s.path.stem[:40]}"
        )

    print("\nTool results by size (~tokens):")
    for name, chars in result_chars.most_common(6):
        print(
            f"  {name:12s} {chars / 4 / 1e6:6.1f}M   results >10k tokens: {big_results[name]}"
        )

    print("\nMost whole-file Reads (no offset/limit):")
    for path, count in reads.most_common(args.top):
        print(f"  {count:4d}  {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
