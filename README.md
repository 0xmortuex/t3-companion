# T3 Companion

A small Windows tray app that adds four things [T3 Code](https://github.com/pingdotgg/t3code) doesn't have. It is separate from T3 Code: it adds no hooks, plugins, MCP servers or prompt text, and it opens T3's database read-only.

- **Tray icon**: blue while an AI works, orange when a chat waits for you, grey when idle.
- **Keep awake**: stops Windows from sleeping while an AI works. The screen can still turn off, and closing a laptop lid still sleeps it.
- **Costs**: tokens and cost per chat, for Claude and Codex.
- **Skills**: shows which of your own skills Claude and Codex have, and links one to the other.
- **Git history**: the branch graph of every repo in your T3 projects.

## Start it

```powershell
uv sync
.venv\Scripts\t3-companion.exe
```

Double-click the tray icon to open the dashboard (`http://127.0.0.1:47831`, reachable only from this PC). Right-click it to turn keep-awake off, start it with Windows, or quit.

## Limits

- Costs are what the same tokens would cost at public API prices, not your bill.
- Gemini (Antigravity) chats have no token log to read, so they show as incomplete.
- It can't stop T3 Code's X button from closing T3 Code.
- It reads T3's private database. A T3 update can change that format; the icon then turns red and the dashboard says what failed.

Errors go to `%LOCALAPPDATA%\t3-companion\log.txt`.

## Test

```powershell
uv run pytest
```
