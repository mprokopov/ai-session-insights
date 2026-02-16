# ai-session-insights

Analyze your AI coding tool sessions across Claude Code, Gemini CLI, and OpenClaw. One script, all tools, unified report.

## What it does

Reads session logs from your local disk and produces a report with:
- Activity chart (messages per day)
- Model usage breakdown
- Tool call rankings
- Session patterns (avg length, longest/shortest)
- Projects worked on
- Time distribution (hourly, day of week)

## Supported tools

| Tool | Log location | Format |
|------|-------------|--------|
| Claude Code | `~/.claude/projects/**/*.jsonl` | JSONL |
| Gemini CLI | `~/.gemini/tmp/**/chats/` | JSON/JSONL |
| OpenClaw | `~/.openclaw/agents/main/sessions/*.jsonl` | JSONL |

## Usage

```bash
# Last 30 days, auto-detect all tools
python3 ai-session-insights.py

# Last 7 days
python3 ai-session-insights.py --days 7

# JSON output (pipe to jq)
python3 ai-session-insights.py --format json

# Custom paths
python3 ai-session-insights.py --claude-path ~/.claude/projects --gemini-path ~/.gemini/tmp
```

## Requirements

- Python 3.6+
- No external dependencies (stdlib only)

## Sample output

```
📊 SUMMARY
  Total sessions:  68
  Total messages:  6243
  Date range:      2026-01-30 → 2026-02-16
  Sources:         claude: 6243

🔧 TOOL USAGE (top 5)
  exec                                      1776
  browser                                    515
  write                                      269
  image                                      246
  read                                       213

🕐 HOUR DISTRIBUTION
  09:00  ██████████████████████████████ 818
  07:00  ██████████████████████████ 715
  08:00  █████████████████████ 596
  05:00  ███████████████████ 538
```

## License

MIT
