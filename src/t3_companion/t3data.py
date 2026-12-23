"""Read-only access to T3 Code's own database: which chats exist and what they are doing."""

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

USERDATA = Path.home() / ".t3" / "userdata"
P = "orchestration_v2_projection_"
ACTIVE = ("queued", "preparing", "starting", "running", "waiting")
# shortcut: a run with no activity for this long counts as stuck, so it can't keep the PC
# awake forever; raise it if real jobs stay silent for longer.
STALE_AFTER = timedelta(hours=1)


def connect(userdata: Path) -> sqlite3.Connection:
    # mode=ro: SQLite itself refuses any write to T3's data.
    uri = (userdata / "statev2.sqlite").as_uri() + "?mode=ro"
    db = sqlite3.connect(uri, uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    return db


def _time(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def status(userdata: Path = USERDATA, now: datetime | None = None) -> dict[str, list[dict]]:
    """Chats that are working, and chats waiting for the user's answer."""
    now = now or datetime.now(timezone.utc)
    marks = ",".join("?" * len(ACTIVE))
    with closing(connect(userdata)) as db:
        waiting = [
            dict(row)
            for row in db.execute(
                f"""select q.thread_id id, t.title, min(q.created_at) since
                    from {P}runtime_requests q
                    join {P}threads t on t.thread_id = q.thread_id
                    where q.status = 'pending' and q.resolved_at is null and t.deleted_at is null
                      and exists (select 1 from {P}runs r
                                  where r.thread_id = q.thread_id and r.status in ({marks}))
                    group by q.thread_id order by since""",
                ACTIVE,
            )
        ]
        blocked = {chat["id"] for chat in waiting}
        working = {}
        for row in db.execute(
            f"""select r.thread_id id, t.title, r.requested_at since,
                       (select max(i.updated_at) from {P}turn_items i where i.run_id = r.run_id) active
                from {P}runs r join {P}threads t on t.thread_id = r.thread_id
                where r.status in ({marks}) and t.deleted_at is null
                order by r.requested_at""",
            ACTIVE,
        ):
            last = max(row["since"], row["active"] or "")
            if row["id"] not in blocked and now - _time(last) < STALE_AFTER:
                working.setdefault(row["id"], {k: row[k] for k in ("id", "title", "since")})
    return {"working": list(working.values()), "waiting": waiting}


def projects(userdata: Path = USERDATA) -> list[dict]:
    with closing(connect(userdata)) as db:
        return [
            dict(row)
            for row in db.execute(
                """select project_id id, title, workspace_root path from projection_projects
                   where deleted_at is null and archived_at is null
                   order by title collate nocase"""
            )
        ]


def repositories(userdata: Path = USERDATA) -> dict[str, dict]:
    """Git folders by id: each project, or the repos directly inside a project that isn't one."""
    found: dict[str, dict] = {}
    seen = set()
    entries = [(p["id"], p["title"], Path(p["path"])) for p in projects(userdata)]
    for project_id, title, folder in entries:
        if (folder / ".git").exists():
            candidates = [(project_id, title, folder)]
        elif folder.is_dir():
            candidates = [
                (f"{project_id}/{child.name}", child.name, child)
                for child in folder.iterdir()
                if (child / ".git").exists()
            ]
        else:
            continue
        for repo_id, name, path in candidates:
            key = str(path).lower()
            if key not in seen:
                seen.add(key)
                found[repo_id] = {"title": name, "path": str(path)}
    return dict(sorted(found.items(), key=lambda item: item[1]["title"].lower()))


def sessions(userdata: Path = USERDATA) -> list[dict]:
    """Every provider session, linked to the top-level chat it was started from."""
    with closing(connect(userdata)) as db:
        names = dict(tuple(row) for row in db.execute("select project_id, title from projection_projects"))
        chats = {}
        for row in db.execute(f"select thread_id, project_id, title, payload_json from {P}threads"):
            lineage = json.loads(row["payload_json"]).get("lineage") or {}
            chats[row["thread_id"]] = {
                "title": row["title"],
                "project": names.get(row["project_id"], "No project"),
                "root": lineage.get("rootThreadId"),
            }
        found = []
        for row in db.execute(f"select thread_id, driver, payload_json from {P}provider_threads"):
            native = (json.loads(row["payload_json"]).get("nativeThreadRef") or {}).get("nativeId")
            if row["thread_id"] not in chats or not native:
                continue
            root = chats[row["thread_id"]]["root"]
            root = root if root in chats else row["thread_id"]
            found.append(
                {
                    "chat": root,
                    "title": chats[root]["title"],
                    "project": chats[root]["project"],
                    "driver": row["driver"],
                    "native_id": native,
                }
            )
        return found
