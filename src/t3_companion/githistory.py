"""Recent commits of a T3 project, read with the installed git."""

import re
import subprocess
from pathlib import Path

SEP = "\x1f"


class GitError(Exception):
    """The message is safe to show."""


def _git(folder: str, *args: str) -> str:
    if not Path(folder).is_dir():
        raise GitError("This project's folder no longer exists")
    result = subprocess.run(
        ["git", "-c", "log.showSignature=false", "-C", folder, *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode != 0:
        if "not a git repository" in result.stderr:
            raise GitError("This project is not a Git repository")
        raise GitError(result.stderr.strip()[:300] or "git failed")
    return result.stdout


def history(folder: str, limit: int = 200) -> list[dict]:
    """Newest first. Lines that only draw the branch graph have just a "graph" value."""
    fields = SEP + SEP.join(("%H", "%h", "%an", "%aI", "%D", "%s"))
    output = _git(folder, "log", "--all", "--graph", f"-n{limit}", f"--format={fields}")
    rows = []
    for line in output.split("\n"):
        graph, separator, rest = line.partition(SEP)
        if not separator:
            if graph.strip():
                rows.append({"graph": graph})
            continue
        sha, short, author, date, refs, subject = rest.split(SEP, 5)
        rows.append(
            {
                "graph": graph,
                "sha": sha,
                "short": short,
                "author": author,
                "date": date,
                "refs": refs.split(", ") if refs else [],
                "subject": subject,
            }
        )
    return rows


def commit(folder: str, sha: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{40,64}", sha):
        raise GitError("Not a commit id")
    return _git(
        folder, "show", "--stat", "--no-ext-diff", "--no-textconv", "--format=%B", sha
    )[:20000]
