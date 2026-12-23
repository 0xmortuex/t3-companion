"""The dashboard's web server. Only this PC can reach it."""

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from urllib.parse import parse_qs, urlsplit

from . import costs, githistory, skills, t3data

PORT = 47831
_costs_lock = threading.Lock()


def _folder(project_id: str) -> str:
    # Only folders T3 already knows, so a request can't point git at any other path.
    repository = t3data.repositories().get(project_id)
    if repository is None:
        raise githistory.GitError("Unknown project")
    return repository["path"]


def _get(path: str, query: dict[str, str]):
    match path:
        case "/api/status":
            return t3data.status()
        case "/api/costs":
            with _costs_lock:  # the first scan is slow; don't run it twice at once
                return costs.chat_costs()
        case "/api/skills":
            return skills.list_skills()
        case "/api/projects":
            return [{"id": i, "title": r["title"]} for i, r in t3data.repositories().items()]
        case "/api/git":
            return githistory.history(_folder(query.get("project", "")))
        case "/api/commit":
            return githistory.commit(_folder(query.get("project", "")), query.get("sha", ""))
    return None


def _post(path: str, data: dict):
    match path:
        case "/api/skills/share":
            skills.share(str(data["name"]), str(data["ai"]))
        case "/api/skills/unshare":
            skills.unshare(str(data["name"]), str(data["ai"]))
        case _:
            return None
    return {"ok": True}


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, kind: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
            "connect-src 'self'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, value: object) -> None:
        self._send(code, json.dumps(value).encode(), "application/json")

    def _allowed(self) -> bool:
        # A website can point its own domain at 127.0.0.1, but its Host header gives it away.
        if self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}":
            return True
        self._json(403, {"error": "Refused"})
        return False

    def _answer(self, action) -> None:
        try:
            result = action()
        except (githistory.GitError, skills.SkillError) as error:
            self._json(400, {"error": str(error)})
        except Exception as error:
            logging.exception("request failed: %s", self.path)
            name = type(error).__name__
            self._json(500, {"error": f"Something failed ({name}). Details are in the log file."})
        else:
            if result is None:
                self._json(404, {"error": "Not found"})
            else:
                self._json(200, result)

    def do_GET(self) -> None:
        if not self._allowed():
            return
        url = urlsplit(self.path)
        if url.path == "/":
            page = files(__package__).joinpath("index.html").read_bytes()
            self._send(200, page, "text/html")
            return
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        self._answer(lambda: _get(url.path, query))

    def do_POST(self) -> None:
        if not self._allowed():
            return
        # Another website can't send this header without permission, which we never give.
        if self.headers.get("X-T3-Companion") != "1":
            self._json(403, {"error": "Refused"})
            return
        body = self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 10_000))
        self._answer(lambda: _post(self.path, json.loads(body)))

    def log_message(self, *args: object) -> None:
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False  # on Windows, reuse would let two copies share the port


def start(port: int = PORT) -> Server:
    server = Server(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
