"""Estimate what each chat used, from the token logs Claude Code and Codex already write."""

import json
import re
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import t3data

CLAUDE_LOGS = Path.home() / ".claude" / "projects"
CODEX_LOGS = (Path.home() / ".codex" / "sessions", Path.home() / ".codex" / "archived_sessions")

# The order of the numbers in every token tuple, and the price field for each.
RATE_KEYS = (
    "input_cost_per_token",
    "output_cost_per_token",
    "cache_read_input_token_cost",
    "cache_creation_input_token_cost",
    "cache_creation_input_token_cost_above_1hr",
)
Tokens = tuple[int, int, int, int, int]
Reply = tuple[str, str, str, Tokens]  # unique id, model, timestamp, tokens

_cache: dict[Path, tuple[tuple[int, int], list[Reply]]] = {}


def _records(path: Path, *markers: str):
    with open(path, encoding="utf-8", errors="replace") as lines:
        for line in lines:
            if not any(marker in line for marker in markers):
                continue
            try:
                yield json.loads(line)
            except ValueError:
                continue  # the last line can be half-written while a chat is running


def parse_claude(path: Path) -> list[Reply]:
    replies: dict[str, Reply] = {}
    for record in _records(path, '"usage"'):
        message = record.get("message")
        if record.get("type") != "assistant" or not isinstance(message, dict):
            continue
        usage, model, reply_id = message.get("usage"), message.get("model"), message.get("id")
        if not usage or not reply_id or model == "<synthetic>":
            continue
        written = usage.get("cache_creation_input_tokens") or 0
        one_hour = (usage.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0
        tokens = (
            usage.get("input_tokens") or 0,
            usage.get("output_tokens") or 0,
            usage.get("cache_read_input_tokens") or 0,
            max(written - one_hour, 0),
            one_hour,
        )
        # One reply is logged once per content block; the last line has the final count.
        replies[reply_id] = (reply_id, model, record.get("timestamp") or "", tokens)
    return list(replies.values())


def parse_codex(path: Path) -> list[Reply]:
    replies: list[Reply] = []
    model, previous = "unknown", None
    for record in _records(path, '"token_count"', '"turn_context"'):
        payload = record.get("payload") or {}
        if record.get("type") == "turn_context":
            model = payload.get("model") or model
        elif payload.get("type") == "token_count" and payload.get("info"):
            total, last = payload["info"]["total_token_usage"], payload["info"]["last_token_usage"]
            if total == previous:
                continue  # the same count is sent again when only the rate limits changed
            previous = total
            read = last.get("cached_input_tokens") or 0
            written = last.get("cache_write_input_tokens") or 0
            # Codex counts cached tokens inside input_tokens; Claude does not.
            fresh = max(last["input_tokens"] - read - written, 0)
            tokens = (fresh, last["output_tokens"], read, written, 0)
            # Timestamp plus running total is the same in a forked copy of the log.
            reply_id = f"codex:{record['timestamp']}:{total['total_tokens']}"
            replies.append((reply_id, model, record["timestamp"], tokens))
    return replies


def _read(path: Path, parse: Callable[[Path], list[Reply]]) -> list[Reply]:
    stat = path.stat()
    stamp = (stat.st_mtime_ns, stat.st_size)
    if path not in _cache or _cache[path][0] != stamp:
        _cache[path] = (stamp, parse(path))
    return _cache[path][1]


def price(model: str, tokens: Tokens, rates: dict) -> float | None:
    """Dollars, or None when a price is unknown (never 0, which would look free)."""
    rate = rates.get(model) or rates.get(re.sub(r"-\d{8}$", "", model)) or {}
    total = 0.0
    for key, count in zip(RATE_KEYS, tokens, strict=True):
        if count:
            if rate.get(key) is None:
                return None
            total += count * rate[key]
    return total


def summarize(
    sessions: list[dict],
    logs: dict[tuple[str, str], list[Reply]],
    rates: dict,
    now: datetime | None = None,
) -> list[dict]:
    week_ago = ((now or datetime.now(timezone.utc)) - timedelta(days=7)).isoformat()
    chats: dict[str, dict] = {}
    seen: set[str] = set()  # a forked chat copies old replies into its own log
    for session in sessions:
        chat = chats.setdefault(
            session["chat"],
            {
                "id": session["chat"],
                "title": session["title"],
                "project": session["project"],
                "tokens": 0,
                "cost": 0.0,
                "cost_week": 0.0,
                "last": "",
                "models": defaultdict(float),
                "unpriced": set(),
                "missing": set(),
            },
        )
        replies = logs.get((session["driver"], session["native_id"]))
        if replies is None:
            chat["missing"].add(session["driver"])
            continue
        for reply_id, model, when, tokens in replies:
            if reply_id in seen:
                continue
            seen.add(reply_id)
            chat["tokens"] += sum(tokens)
            chat["last"] = max(chat["last"], when)
            cost = price(model, tokens, rates)
            if cost is None:
                chat["unpriced"].add(model)
                continue
            chat["cost"] += cost
            chat["models"][model] += cost
            if when >= week_ago:
                chat["cost_week"] += cost
    for chat in chats.values():
        chat["models"] = dict(sorted(chat["models"].items(), key=lambda item: -item[1]))
        chat["unpriced"], chat["missing"] = sorted(chat["unpriced"]), sorted(chat["missing"])
    return sorted(chats.values(), key=lambda chat: -chat["cost"])


def chat_costs() -> list[dict]:
    sessions = t3data.sessions()
    claude = {path.stem: path for path in CLAUDE_LOGS.glob("*/*.jsonl")}
    # Codex names its logs rollout-<date>-<session id>.jsonl
    codex = {path.stem[-36:]: path for root in CODEX_LOGS for path in root.glob("**/*.jsonl")}
    logs: dict[tuple[str, str], list[Reply]] = {}
    for session in sessions:
        driver, native = session["driver"], session["native_id"]
        if driver == "claudeAgent" and native in claude:
            main = claude[native]
            paths = [main, *(main.parent / native / "subagents").glob("**/*.jsonl")]
            logs[driver, native] = [reply for path in paths for reply in _read(path, parse_claude)]
        elif driver == "codex" and native in codex:
            logs[driver, native] = _read(codex[native], parse_codex)
    rates = json.loads((t3data.USERDATA / "usage-model-rates.json").read_text(encoding="utf-8"))
    return summarize(sessions, logs, rates["document"])
