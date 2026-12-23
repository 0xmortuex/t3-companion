import http.client
import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone

import pytest

from t3_companion import costs, githistory, skills, t3data, web

P = t3data.P
NOW = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)
RATES = {"m": {key: 1.0 for key in costs.RATE_KEYS}}


@pytest.fixture
def userdata(tmp_path):
    db = sqlite3.connect(tmp_path / "statev2.sqlite")
    db.executescript(
        f"""
        create table projection_projects (project_id, title, workspace_root, deleted_at, archived_at);
        create table {P}threads (thread_id, project_id, title, deleted_at, payload_json);
        create table {P}runs (run_id, thread_id, status, requested_at);
        create table {P}turn_items (run_id, updated_at);
        create table {P}runtime_requests (thread_id, status, created_at, resolved_at);
        create table {P}provider_threads (thread_id, driver, payload_json);
        """
    )
    for name in ("busy", "asking", "stuck", "done"):
        db.execute(f"insert into {P}threads values (?, 'p', ?, null, '{{}}')", (name, name))
    db.executemany(
        f"insert into {P}runs values (?, ?, ?, ?)",
        [
            ("r1", "busy", "running", "2026-01-10T06:00:00.000Z"),
            ("r2", "asking", "running", "2026-01-10T11:55:00.000Z"),
            ("r3", "stuck", "running", "2026-01-10T06:00:00.000Z"),
            ("r4", "done", "completed", "2026-01-10T11:59:00.000Z"),
        ],
    )
    db.execute(f"insert into {P}turn_items values ('r1', '2026-01-10T11:58:00.000Z')")
    db.executemany(
        f"insert into {P}runtime_requests values (?, 'pending', '2026-01-10T11:56:00.000Z', null)",
        [("asking",), ("done",)],
    )
    db.commit()
    db.close()
    return tmp_path


def test_status_separates_working_waiting_and_stuck(userdata):
    result = t3data.status(userdata, NOW)
    assert [chat["id"] for chat in result["working"]] == ["busy"]
    assert [chat["id"] for chat in result["waiting"]] == ["asking"]


def test_t3_database_cannot_be_written(userdata):
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        t3data.connect(userdata).execute(f"delete from {P}threads")


def test_repositories_inside_a_plain_project_folder_are_found(userdata, tmp_path):
    (tmp_path / "all" / "repo" / ".git").mkdir(parents=True)
    (tmp_path / "all" / "notes").mkdir()
    db = sqlite3.connect(tmp_path / "statev2.sqlite")
    for project, folder in (("p1", "all"), ("p2", "all/repo"), ("p3", "gone")):
        db.execute(
            "insert into projection_projects values (?, ?, ?, null, null)",
            (project, project, str(tmp_path / folder)),
        )
    db.commit()
    db.close()
    assert [r["title"] for r in t3data.repositories(userdata).values()] == ["repo"]


def test_claude_log_counts_each_reply_once(tmp_path):
    def line(output):
        usage = {
            "input_tokens": 1,
            "output_tokens": output,
            "cache_read_input_tokens": 5,
            "cache_creation_input_tokens": 10,
            "cache_creation": {"ephemeral_1h_input_tokens": 4},
        }
        message = {"id": "a", "model": "m", "usage": usage}
        return json.dumps({"type": "assistant", "timestamp": "t", "message": message})

    log = tmp_path / "log.jsonl"
    log.write_text(line(2) + "\n" + line(3) + "\n" + line(9)[:-5])
    assert costs.parse_claude(log) == [("a", "m", "t", (1, 3, 5, 6, 4))]


def test_codex_log_ignores_repeats_and_splits_cached_tokens(tmp_path):
    def count(total):
        last = {
            "input_tokens": 10,
            "cached_input_tokens": 6,
            "cache_write_input_tokens": 1,
            "output_tokens": 2,
        }
        info = {"total_token_usage": {"total_tokens": total}, "last_token_usage": last}
        return {"timestamp": "t", "payload": {"type": "token_count", "info": info}}

    log = tmp_path / "log.jsonl"
    context = {"type": "turn_context", "payload": {"model": "m"}}
    log.write_text("\n".join(map(json.dumps, [context, count(12), count(12), count(24)])))
    replies = costs.parse_codex(log)
    assert [reply[1:] for reply in replies] == [("m", "t", (3, 2, 6, 1, 0))] * 2
    assert replies[0][0] != replies[1][0]


def test_costs_group_helpers_and_never_count_a_reply_twice():
    base = {"chat": "c", "title": "Chat", "project": "P", "driver": "claudeAgent"}
    old = ("a", "m", "2025-01-01T00:00:00Z", (1, 0, 0, 0, 0))
    new = ("b", "m", "2026-01-09T00:00:00Z", (2, 0, 0, 0, 0))
    chats = costs.summarize(
        [{**base, "native_id": "1"}, {**base, "native_id": "2"}, {**base, "native_id": "3"}],
        {("claudeAgent", "1"): [old], ("claudeAgent", "2"): [old, new]},
        RATES,
        NOW,
    )
    assert len(chats) == 1
    assert (chats[0]["tokens"], chats[0]["cost"], chats[0]["cost_week"]) == (3, 3.0, 2.0)
    assert chats[0]["missing"] == ["claudeAgent"]


def test_unknown_price_is_reported_not_free():
    assert costs.price("new-model", (1, 1, 0, 0, 0), RATES) is None
    assert costs.price("m-20260101", (1, 1, 0, 0, 0), RATES) == 2.0


@pytest.mark.skipif(sys.platform != "win32", reason="uses Windows junctions")
def test_sharing_links_and_never_overwrites_or_deletes(tmp_path):
    folders = {"Claude": tmp_path / "claude", "Codex": tmp_path / "codex"}
    for ai, folder in folders.items():
        (folder / "both").mkdir(parents=True)
        (folder / "both" / "SKILL.md").write_text(f"description: {ai}")
    (folders["Claude"] / "one").mkdir()
    (folders["Claude"] / "one" / "SKILL.md").write_text("description: x")

    skills.share("one", "Codex", folders)
    listed = {skill["name"]: skill for skill in skills.list_skills(folders)}
    assert listed["one"]["in"] == {"Claude": {"linked": False}, "Codex": {"linked": True}}
    assert listed["both"]["different"] and not listed["one"]["different"]

    skills.unshare("one", "Codex", folders)
    assert (folders["Claude"] / "one" / "SKILL.md").exists()
    assert not (folders["Codex"] / "one").exists()

    with pytest.raises(skills.SkillError, match="already has"):
        skills.share("both", "Codex", folders)
    with pytest.raises(skills.SkillError, match="real folder"):
        skills.unshare("both", "Codex", folders)
    for name in ("..", "a/b", "a\\b", "C:x", ""):
        with pytest.raises(skills.SkillError, match="Unknown"):
            skills.share(name, "Codex", folders)
    assert (folders["Codex"] / "both" / "SKILL.md").read_text() == "description: Codex"


def test_git_history_and_commit(tmp_path):
    def git(*args):
        identity = ["-c", "user.name=T", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
        subprocess.run(["git", "-C", str(tmp_path), *identity, *args], check=True, capture_output=True)

    git("init", "-b", "main")
    assert githistory.history(str(tmp_path)) == []
    (tmp_path / "file.txt").write_text("x")
    git("add", ".")
    git("commit", "-m", "First <b>")
    row = githistory.history(str(tmp_path))[0]
    assert (row["subject"], row["author"], row["refs"]) == ("First <b>", "T", ["HEAD -> main"])
    assert "file.txt" in githistory.commit(str(tmp_path), row["sha"])
    with pytest.raises(githistory.GitError, match="Not a commit id"):
        githistory.commit(str(tmp_path), "--output=x")


def test_server_refuses_other_websites(monkeypatch):
    shared = []
    monkeypatch.setattr(web.skills, "share", lambda name, ai: shared.append((name, ai)))
    monkeypatch.setattr(web.t3data, "status", lambda: {"working": [], "waiting": []})
    server = web.start(0)
    local = f"127.0.0.1:{server.server_port}"

    def call(method, path, headers, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        connection.request(method, path, body, headers)
        status = connection.getresponse().status
        connection.close()
        return status

    try:
        body = json.dumps({"name": "s", "ai": "Codex"})
        assert call("GET", "/", {"Host": local}) == 200
        assert call("GET", "/api/status", {"Host": local}) == 200
        assert call("GET", "/api/status", {"Host": "evil.example"}) == 403
        assert call("POST", "/api/skills/share", {"Host": local}, body) == 403
        assert shared == []
        allowed = {"Host": local, "X-T3-Companion": "1"}
        assert call("POST", "/api/skills/share", allowed, body) == 200
        assert shared == [("s", "Codex")]
    finally:
        server.shutdown()
        server.server_close()
