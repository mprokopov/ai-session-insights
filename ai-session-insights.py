#!/usr/bin/env python3
"""
ai-session-insights.py — Analyze AI coding tool session logs (Claude Code & Gemini CLI)

Parses JSONL session files from Claude Code (~/.claude/projects/) and Gemini CLI
(~/.gemini/tmp/), producing a unified insights report with activity patterns,
tool usage, model breakdown, and more.

Examples:
    python3 ai-session-insights.py
    python3 ai-session-insights.py --days 7
    python3 ai-session-insights.py --format json
    python3 ai-session-insights.py --path ~/.claude/projects --days 14
    python3 ai-session-insights.py --claude-path ~/.claude/projects --gemini-path ~/.gemini/tmp
"""

import argparse
import json
import os
import sys
import glob
import datetime
from collections import Counter, defaultdict
from pathlib import Path

# ─── Constants ───────────────────────────────────────────────────────────────

DEFAULT_CLAUDE_PATH = os.path.expanduser("~/.claude/projects")
DEFAULT_GEMINI_PATH = os.path.expanduser("~/.gemini/tmp")
DEFAULT_OPENCLAW_PATH = os.path.expanduser("~/.openclaw/agents/main/sessions")
DEFAULT_DAYS = 30


# ─── Parsing: Claude Code ────────────────────────────────────────────────────
# Claude Code stores sessions as JSONL files under ~/.claude/projects/<path>/*.jsonl
# Each line is a JSON object. Key fields:
#   - type: "user" | "assistant" | "file-history-snapshot" (we skip snapshots)
#   - message.role: "user" | "assistant"
#   - message.content: string (user) or array of {type, text/name/input} (assistant)
#   - message.model: model name on assistant messages
#   - timestamp: ISO-8601 string
#   - sessionId: groups lines into sessions
#   - cwd: working directory (tells us the project)

def parse_claude_sessions(base_path, cutoff_dt):
    """Walk all .jsonl files under base_path, yield structured message dicts."""
    base = Path(base_path)
    if not base.exists():
        return

    for jsonl_file in base.rglob("*.jsonl"):
        # Track per-file session ID (OpenClaw has a "session" header line)
        file_session_id = jsonl_file.stem
        file_cwd = ""
        for line_no, line in enumerate(_read_lines(jsonl_file), 1):
            try:
                obj = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                continue  # skip malformed lines

            # Capture session header (OpenClaw format)
            if obj.get("type") == "session":
                file_session_id = obj.get("id", file_session_id)
                file_cwd = obj.get("cwd", "")
                continue

            # Parse timestamp; skip if outside window
            ts = _parse_ts(obj.get("timestamp"))
            if ts is None or ts < cutoff_dt:
                continue

            msg_type = obj.get("type", "")
            # Support both Claude Code format (type="user"/"assistant")
            # and OpenClaw format (type="message" with message.role)
            if msg_type not in ("user", "assistant", "message"):
                continue

            message = obj.get("message", {})
            role = message.get("role", msg_type)
            if role not in ("user", "assistant"):
                continue
            model = message.get("model")
            session_id = obj.get("sessionId") or file_session_id
            cwd = obj.get("cwd", "") or file_cwd
            branch = obj.get("gitBranch", "")

            # Extract tool calls from assistant content array
            # Claude Code: [{type:"tool_use", name:"..."}]
            # OpenClaw:    [{type:"toolCall", name:"..."}]
            tools_used = []
            content = message.get("content", "")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") in ("tool_use", "toolCall"):
                        tools_used.append(block.get("name", "unknown_tool"))

            yield {
                "source": "claude",
                "role": role,
                "model": model,
                "session_id": session_id,
                "timestamp": ts,
                "cwd": cwd,
                "branch": branch,
                "tools": tools_used,
            }


# ─── Parsing: Gemini CLI ─────────────────────────────────────────────────────
# Gemini CLI stores chat logs under ~/.gemini/tmp/<project>/chats/
# Files are JSON (not JSONL). Structure varies but typically contains:
#   - prompts/responses with role, parts (text, functionCall, functionResponse)
#   - token usage: usageMetadata with promptTokenCount, candidatesTokenCount, cachedContentTokenCount

def parse_gemini_sessions(base_path, cutoff_dt):
    """Walk Gemini chat files, yield structured message dicts."""
    base = Path(base_path)
    if not base.exists():
        return

    # Try both .json files and plain files in chats/ directories
    for chat_file in list(base.rglob("chats/*.json")) + list(base.rglob("chats/*")):
        if chat_file.is_dir():
            continue
        # Use file mtime as fallback timestamp
        try:
            file_mtime = datetime.datetime.fromtimestamp(chat_file.stat().st_mtime)
        except OSError:
            continue
        if file_mtime < cutoff_dt:
            continue

        data = _read_json_or_jsonl(chat_file)
        if data is None:
            continue

        # Gemini session ID from filename
        session_id = f"gemini-{chat_file.stem}"
        # Project from parent dirs
        project = chat_file.parent.parent.name

        messages = []
        if isinstance(data, list):
            messages = data
        elif isinstance(data, dict):
            # Could be a single object or have a messages/history key
            for key in ("messages", "history", "contents"):
                if key in data and isinstance(data[key], list):
                    messages = data[key]
                    break
            if not messages:
                messages = [data]

        for msg in messages:
            if not isinstance(msg, dict):
                continue
            role = msg.get("role", "unknown")
            ts = _parse_ts(msg.get("timestamp") or msg.get("createTime")) or file_mtime

            if ts < cutoff_dt:
                continue

            # Extract tool calls from parts
            tools_used = []
            parts = msg.get("parts", [])
            if isinstance(parts, list):
                for part in parts:
                    if isinstance(part, dict):
                        fc = part.get("functionCall")
                        if fc and isinstance(fc, dict):
                            tools_used.append(fc.get("name", "unknown_tool"))

            model = msg.get("model") or msg.get("modelId")

            yield {
                "source": "gemini",
                "role": role,
                "model": model,
                "session_id": session_id,
                "timestamp": ts,
                "cwd": project,
                "branch": "",
                "tools": tools_used,
            }


# ─── Helpers ──────────────────────────────────────────────────────────────────

def _read_lines(path):
    """Read lines from a file, handling encoding errors."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if line:
                    yield line
    except (OSError, PermissionError):
        return

def _read_json_or_jsonl(path):
    """Try reading as JSON first, then as JSONL (list of objects)."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except (OSError, PermissionError):
        return None
    # Try full JSON parse
    try:
        return json.loads(text)
    except (json.JSONDecodeError, ValueError):
        pass
    # Try JSONL
    results = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            results.append(json.loads(line))
        except (json.JSONDecodeError, ValueError):
            continue
    return results if results else None

def _parse_ts(value):
    """Parse a timestamp string into a datetime. Returns None on failure."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.datetime.fromtimestamp(value / 1000 if value > 1e12 else value)
        except (OSError, ValueError, OverflowError):
            return None
    if not isinstance(value, str):
        return None
    # Try common formats
    for fmt in (
        "%Y-%m-%dT%H:%M:%S.%fZ",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%dT%H:%M:%S.%f%z",
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%S.%f",
        "%Y-%m-%dT%H:%M:%S",
    ):
        try:
            dt = datetime.datetime.strptime(value, fmt)
            # Strip tzinfo for consistent comparison
            return dt.replace(tzinfo=None)
        except ValueError:
            continue
    return None


# ─── Analysis ─────────────────────────────────────────────────────────────────

def analyze(messages):
    """Build the full report dict from a list of message dicts."""
    if not messages:
        return None

    # Sort by timestamp
    messages.sort(key=lambda m: m["timestamp"])

    # Basic counters
    total = len(messages)
    sources = Counter(m["source"] for m in messages)
    date_range = (messages[0]["timestamp"], messages[-1]["timestamp"])

    # Sessions
    sessions = defaultdict(list)
    for m in messages:
        sessions[m["session_id"]].append(m)

    # Models (from assistant messages only)
    models = Counter()
    for m in messages:
        if m["model"]:
            models[m["model"]] += 1

    # Tool usage
    tools = Counter()
    for m in messages:
        for t in m["tools"]:
            tools[t] += 1

    # Messages per day
    days = Counter()
    for m in messages:
        days[m["timestamp"].strftime("%Y-%m-%d")] += 1

    # Sessions per day
    sessions_per_day = Counter()
    for sid, msgs in sessions.items():
        day = msgs[0]["timestamp"].strftime("%Y-%m-%d")
        sessions_per_day[day] += 1

    # Hour distribution
    hours = Counter(m["timestamp"].hour for m in messages)

    # Day-of-week distribution
    dow = Counter(m["timestamp"].strftime("%a") for m in messages)

    # Projects (from cwd)
    projects = Counter()
    for sid, msgs in sessions.items():
        cwd = msgs[0].get("cwd", "") or "unknown"
        # Simplify path to last 2 components
        parts = Path(cwd).parts
        proj = "/".join(parts[-2:]) if len(parts) >= 2 else cwd
        if proj:
            projects[proj] += 1

    # Session lengths
    session_lengths = {sid: len(msgs) for sid, msgs in sessions.items()}
    avg_len = sum(session_lengths.values()) / len(session_lengths) if session_lengths else 0
    longest_sid = max(session_lengths, key=session_lengths.get) if session_lengths else None
    shortest_sid = min(session_lengths, key=session_lengths.get) if session_lengths else None

    return {
        "total_messages": total,
        "total_sessions": len(sessions),
        "sources": dict(sources),
        "date_range": [date_range[0].isoformat(), date_range[1].isoformat()],
        "models": dict(models.most_common()),
        "tools": dict(tools.most_common(20)),
        "messages_per_day": dict(sorted(days.items())),
        "sessions_per_day": dict(sorted(sessions_per_day.items())),
        "hours": {str(h): hours.get(h, 0) for h in range(24)},
        "day_of_week": dict(dow.most_common()),
        "projects": dict(projects.most_common(15)),
        "session_avg_messages": round(avg_len, 1),
        "session_longest": {"id": longest_sid, "messages": session_lengths.get(longest_sid, 0)} if longest_sid else None,
        "session_shortest": {"id": shortest_sid, "messages": session_lengths.get(shortest_sid, 0)} if shortest_sid else None,
    }


# ─── Text Report ──────────────────────────────────────────────────────────────

def format_text(report):
    """Render the report dict as a human-readable text report."""
    lines = []
    w = lines.append

    w("=" * 60)
    w("  AI Session Insights Report")
    w("=" * 60)

    # 1. Summary
    w("\n📊 SUMMARY")
    w(f"  Total sessions:  {report['total_sessions']}")
    w(f"  Total messages:  {report['total_messages']}")
    w(f"  Date range:      {report['date_range'][0][:10]} → {report['date_range'][1][:10]}")
    w(f"  Sources:         {', '.join(f'{k}: {v}' for k, v in report['sources'].items())}")
    w(f"  Unique tools:    {len(report['tools'])}")

    # 2. Activity — ASCII bar chart of messages per day
    w("\n📈 ACTIVITY (messages/day)")
    mpd = report["messages_per_day"]
    if mpd:
        max_val = max(mpd.values())
        bar_width = 40
        for day, count in mpd.items():
            bar_len = int(count / max_val * bar_width) if max_val else 0
            w(f"  {day[5:]}  {'█' * bar_len} {count}")

    # 3. Models
    w("\n🤖 MODELS")
    for model, count in report["models"].items():
        w(f"  {model:45s} {count:>5}")

    # 4. Tool usage
    w("\n🔧 TOOL USAGE (top 15)")
    for tool, count in list(report["tools"].items())[:15]:
        w(f"  {tool:40s} {count:>5}")

    # 5. Session patterns
    w("\n📋 SESSION PATTERNS")
    w(f"  Avg messages/session:  {report['session_avg_messages']}")
    if report["session_longest"]:
        w(f"  Longest session:       {report['session_longest']['messages']} messages ({report['session_longest']['id'][:16]}...)")
    if report["session_shortest"]:
        w(f"  Shortest session:      {report['session_shortest']['messages']} messages")

    # 6. Projects
    w("\n📁 PROJECTS (by session count)")
    for proj, count in report["projects"].items():
        w(f"  {proj:45s} {count:>3} sessions")

    # 7. Time distribution
    w("\n🕐 HOUR DISTRIBUTION")
    hours = report["hours"]
    max_h = max(int(v) for v in hours.values()) if hours else 1
    for h in range(24):
        val = int(hours.get(str(h), 0))
        bar_len = int(val / max_h * 30) if max_h else 0
        w(f"  {h:02d}:00  {'█' * bar_len} {val}")

    w("\n🗓  DAY OF WEEK")
    for day, count in report["day_of_week"].items():
        w(f"  {day:4s} {count:>5}")

    w("\n" + "=" * 60)
    return "\n".join(lines)


# ─── Main ─────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Analyze AI coding tool session logs (Claude Code & Gemini CLI)",
        epilog="""Examples:
  %(prog)s                          # Analyze last 30 days, auto-detect paths
  %(prog)s --days 7                 # Last 7 days only
  %(prog)s --format json            # JSON output (pipe to jq)
  %(prog)s --claude-path ~/my-claude --days 14
""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS, help=f"Analysis window in days (default: {DEFAULT_DAYS})")
    parser.add_argument("--format", choices=["text", "json"], default="text", help="Output format (default: text)")
    parser.add_argument("--path", help="Override BOTH Claude and Gemini base paths (looks for projects/ and tmp/ inside)")
    parser.add_argument("--claude-path", default=DEFAULT_CLAUDE_PATH, help=f"Claude Code projects path (default: {DEFAULT_CLAUDE_PATH})")
    parser.add_argument("--gemini-path", default=DEFAULT_GEMINI_PATH, help=f"Gemini CLI tmp path (default: {DEFAULT_GEMINI_PATH})")
    parser.add_argument("--openclaw-path", default=DEFAULT_OPENCLAW_PATH, help=f"OpenClaw sessions path (default: {DEFAULT_OPENCLAW_PATH})")
    args = parser.parse_args()

    if args.path:
        args.claude_path = args.path
        args.gemini_path = args.path

    cutoff = datetime.datetime.now() - datetime.timedelta(days=args.days)

    # Collect messages from all sources
    messages = []
    found_sources = []

    if os.path.isdir(args.claude_path):
        found_sources.append(f"Claude Code ({args.claude_path})")
        messages.extend(parse_claude_sessions(args.claude_path, cutoff))

    if os.path.isdir(args.gemini_path):
        found_sources.append(f"Gemini CLI ({args.gemini_path})")
        messages.extend(parse_gemini_sessions(args.gemini_path, cutoff))

    # OpenClaw uses the same JSONL format as Claude Code (with minor differences handled in parser)
    if os.path.isdir(args.openclaw_path) and args.openclaw_path != args.claude_path:
        found_sources.append(f"OpenClaw ({args.openclaw_path})")
        messages.extend(parse_claude_sessions(args.openclaw_path, cutoff))

    if not found_sources:
        print("⚠  No data directories found. Checked:", file=sys.stderr)
        print(f"   Claude: {args.claude_path}", file=sys.stderr)
        print(f"   Gemini: {args.gemini_path}", file=sys.stderr)
        sys.exit(1)

    if not messages:
        print(f"⚠  No messages found in the last {args.days} days.", file=sys.stderr)
        print(f"   Sources checked: {', '.join(found_sources)}", file=sys.stderr)
        sys.exit(0)

    report = analyze(messages)
    if report is None:
        print("⚠  Analysis produced no results.", file=sys.stderr)
        sys.exit(0)

    if args.format == "json":
        print(json.dumps(report, indent=2))
    else:
        print(format_text(report))


if __name__ == "__main__":
    main()
