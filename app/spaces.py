"""Named note spaces.

Each note belongs to a space. A space is just a name — using it creates it implicitly.
"""
import re

from app.db import cursor, reading

DEFAULT_SPACE = "default"
GLOBAL_SPACE = "global"  # agent profile: cross-project preferences

_SPACE_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")


def normalize_space(name: str) -> str:
    """Lowercase, hyphenate separators, validate. Raises ValueError on junk."""
    name = re.sub(r"[\s_]+", "-", name.strip().lower())
    if not _SPACE_RE.fullmatch(name):
        raise ValueError(f"Invalid space name: {name!r} (use letters, digits, dashes)")
    return name


def list_spaces() -> list[dict]:
    """Every space that has notes, with its note count, sorted by name."""
    with reading() as conn:
        rows = conn.execute(
            "SELECT space, COUNT(*) AS notes FROM notes "
            "GROUP BY space ORDER BY space"
        ).fetchall()
    return [{"space": r["space"], "notes": r["notes"]} for r in rows]


def delete_space(space: str) -> int:
    """Hard delete every note in a space from notes, FTS and the vector index, in one transaction.
    Returns the number of notes deleted (0 if the space has none)."""
    with cursor() as cur:
        ids = "SELECT id FROM notes WHERE space = ?"
        cur.execute(f"DELETE FROM notes_fts WHERE note_id IN ({ids})", (space,))
        cur.execute(f"DELETE FROM note_vectors WHERE note_id IN ({ids})", (space,))
        return cur.execute("DELETE FROM notes WHERE space = ?", (space,)).rowcount
