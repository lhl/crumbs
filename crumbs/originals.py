"""Find originals by content. A path on its own is never proof of identity."""

from collections import defaultdict
import hashlib
import hmac
from pathlib import Path
import re

from . import config

IMAGE_CODERS = {
    ".heic": "heic", ".jpg": "jpeg", ".jpeg": "jpeg", ".png": "png", ".webp": "webp", ".dng": "dng",
}
IMAGE_EXTS = frozenset(IMAGE_CODERS)


def asset_key(secret, identifier):
    """Only match UUID-shaped content tags and keep the comparison archive-local."""
    if not isinstance(identifier, str) or not re.fullmatch(
            r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}", identifier):
        return None
    if identifier == "00000000-0000-0000-0000-000000000000":
        return None
    return hmac.digest(secret, b"asset:" + identifier.lower().encode(), "sha256").hex()


def content_hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def locations(conn, media_id=None):
    paths = defaultdict(list)
    sql = "SELECT media_id,source_path FROM media_locations"
    if media_id is not None:
        sql += " WHERE media_id=?"
    sql += " ORDER BY import_id DESC,source_path"
    for mid, path in conn.execute(sql, () if media_id is None else (media_id,)):
        paths[mid].append(Path(path))
    return paths


def candidates(source: str, extra=()):
    original = Path(source)
    primary = [original] if original.is_absolute() else [config.REPO_ROOT / original, original.absolute()]
    return list(dict.fromkeys([*primary, *extra]))


def verified(source, digest, extra=()):
    """Verify at use time, including the primary path. Files may have been replaced."""
    status = "missing"
    for path in candidates(source, extra):
        try:
            if path.is_symlink():
                status = "symlink"
            elif path.is_file():
                if content_hash(path) == digest:
                    return path, "matched"
                status = "mismatch"
        except OSError:
            status = "unreadable"
    return None, status


def remember(conn, pairs, import_id=None, root=None):
    """Called in the same transaction as the import of a duplicate."""
    linked = 0
    for digest, path in pairs:
        row = conn.execute("SELECT id,source_path FROM media_items WHERE content_hash=?", (digest,)).fetchone()
        if row is None or Path(path) in candidates(row["source_path"]):
            continue
        if import_id is None:
            if conn.execute("SELECT 1 FROM media_locations WHERE media_id=? AND source_path=?",
                            (row["id"], str(path))).fetchone():
                continue
            import_id = conn.execute("""INSERT INTO source_imports(kind,scope,source_ref)
                                        VALUES ('photo-locations','relocated originals',?)""", (str(root),)).lastrowid
        linked += conn.execute("""INSERT INTO media_locations(media_id,source_path,import_id)
                                  VALUES (?,?,?) ON CONFLICT(media_id,source_path) DO NOTHING""",
                               (row["id"], str(path), import_id)).rowcount
    return linked


def relink(conn, root: Path, *more: Path):
    """Check one directory or specific files without adding photos or changing metadata."""
    selected = list(dict.fromkeys(p.expanduser().absolute() for p in (root, *more)))
    directory = len(selected) == 1 and selected[0].is_dir()
    if not directory and any(p.suffix.lower() not in IMAGE_EXTS or p.is_symlink() or not p.is_file()
                             for p in selected):
        raise ValueError("Select one photo directory or individual supported photo files without symlinks")
    paths = selected[0].rglob("*") if directory else selected
    known = {r[0] for r in conn.execute("SELECT content_hash FROM media_items")}
    stats = {"scanned": 0, "matched": 0, "matched_photos": 0, "linked": 0, "skipped_symlinks": 0}
    matches = []
    for path in paths:
        if path.suffix.lower() not in IMAGE_EXTS:
            continue
        if path.is_symlink():
            stats["skipped_symlinks"] += 1
            continue
        if not path.is_file():
            continue
        stats["scanned"] += 1
        digest = content_hash(path)
        if digest in known:
            matches.append((digest, path))
    stats["matched"] = len(matches)
    stats["matched_photos"] = len({digest for digest, _ in matches})
    if matches:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            stats["linked"] = remember(conn, matches, root=selected[0] if directory else "selected files")
    return stats
