"""List the skills each AI has, and share one between Claude and Codex with a folder link."""

import hashlib
import os
from pathlib import Path

FOLDERS = {
    "Claude": Path.home() / ".claude" / "skills",
    "Codex": Path.home() / ".agents" / "skills",
}


class SkillError(Exception):
    """The message is safe to show."""


def _description(skill_file: Path) -> str:
    lines = skill_file.read_text(encoding="utf-8", errors="replace").splitlines()[:40]
    for number, line in enumerate(lines):
        if line.startswith("description:"):
            text = line.removeprefix("description:").strip()
            if text in ("", ">", "|", ">-", "|-") and number + 1 < len(lines):
                text = lines[number + 1].strip()
            return text.strip("\"'")[:240]
    return ""


def list_skills(folders: dict[str, Path] | None = None) -> list[dict]:
    found: dict[str, dict] = {}
    for ai, folder in (folders or FOLDERS).items():
        if not folder.is_dir():
            continue
        for skill in folder.iterdir():
            file = skill / "SKILL.md"
            if skill.name.startswith(".") or not file.is_file():
                continue
            entry = found.setdefault(
                skill.name,
                {"name": skill.name, "description": _description(file), "in": {}, "hashes": set()},
            )
            entry["in"][ai] = {"linked": skill.is_junction() or skill.is_symlink()}
            entry["hashes"].add(hashlib.sha256(file.read_bytes()).hexdigest())
    result = []
    for entry in sorted(found.values(), key=lambda entry: entry["name"].lower()):
        entry["different"] = len(entry.pop("hashes")) > 1
        result.append(entry)
    return result


def _path(name: str, ai: str, folders: dict[str, Path]) -> Path:
    if ai not in folders or name in ("", ".", "..") or any(c in name for c in '/\\:*?"<>|'):
        raise SkillError("Unknown skill or AI")
    return folders[ai] / name


def share(name: str, ai: str, folders: dict[str, Path] | None = None) -> None:
    """Link a skill into this AI's folder, so both AIs always use the same files."""
    folders = folders or FOLDERS
    target = _path(name, ai, folders)
    sources = [folder / name for other, folder in folders.items() if other != ai]
    source = next((path for path in sources if (path / "SKILL.md").is_file()), None)
    if source is None:
        raise SkillError(f"No other AI has a skill called '{name}'")
    if os.path.lexists(target):
        raise SkillError(f"{ai} already has a skill called '{name}'. Nothing was changed.")
    import _winapi  # a junction, unlike a symlink, needs no admin rights on Windows

    target.parent.mkdir(parents=True, exist_ok=True)
    _winapi.CreateJunction(str(source.resolve()), str(target))


def unshare(name: str, ai: str, folders: dict[str, Path] | None = None) -> None:
    """Remove a link. A real skill folder is never deleted."""
    target = _path(name, ai, folders or FOLDERS)
    if not target.is_junction():
        raise SkillError(f"'{name}' is a real folder in {ai}, not a link. Nothing was changed.")
    os.rmdir(target)  # removes the junction itself, not the files behind it
