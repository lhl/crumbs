"""Private, portable snapshots of Crumbs evidence. Never modify or migrate the source."""

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import tempfile

from . import config, migrations

MANIFEST = "crumbs-snapshot.json"


class InsufficientSpace(ValueError):
    """The destination does not have the requested backup space."""


def database_budget(database_bytes):
    """Leave working space for writes and compaction on the server volume."""
    return 2 * database_bytes + 64 * 1024**2


def _database_bytes(conn):
    pages = conn.execute("PRAGMA main.page_count").fetchone()[0]
    return pages * conn.execute("PRAGMA main.page_size").fetchone()[0]


def _image_keys(conn):
    for (key,) in conn.execute("SELECT content_hash FROM media_items ORDER BY content_hash"):
        if not isinstance(key, str) or not re.fullmatch("[a-zA-Z0-9_-]{1,128}", key):
            raise ValueError("Invalid analysis image name.")
        yield key


def _volume(parent):
    """Find the target filesystem even before a new backup directory exists."""
    path = parent.expanduser().resolve()
    while not path.exists():
        if path.parent == path:
            raise ValueError("Cannot locate the destination volume.")
        path = path.parent
    if not path.is_dir():
        raise ValueError("Choose a directory for backups.")
    return path


def storage(conn, parent=None):
    """Estimate a snapshot without copying files or disclosing identifiers.

    Read the live page count (including committed WAL changes), then release
    the read snapshot before inspecting the referenced JPEGs. The compacted
    database and filesystem allocations can differ from this estimate.
    """
    conn.execute("SAVEPOINT storage_read")
    try:
        db_bytes = _database_bytes(conn)
        db_path = next(r[2] for r in conn.execute("PRAGMA database_list") if r[1] == "main")
        keys = list(_image_keys(conn))
    finally:
        conn.execute("RELEASE storage_read")
    directory = config.DATA_DIR.resolve()
    kind = "custom"
    if directory == (config.REPO_ROOT / "data" / "crumbs").resolve():
        kind = "default"
    elif directory == (config.REPO_ROOT / "data" / "crumbs-shisa").resolve():
        kind = "shisa"
    target = _volume(parent if parent is not None else directory / "backups")
    free = shutil.disk_usage(target).free
    missing = size = 0
    if config.ANALYSIS_DIR.is_symlink():
        missing = len(keys)
    else:
        for key in keys:
            try:
                file = (config.ANALYSIS_DIR / f"{key}.jpg").lstat()
            except OSError:
                missing += 1
                continue
            if stat.S_ISREG(file.st_mode):
                size += file.st_size
            else:
                missing += 1
    return {
        "data_directory": kind,
        "separate_database": not db_path or Path(db_path).resolve() != directory / "crumbs.db",
        "database_bytes": db_bytes,
        "analysis_bytes": size, "analysis_referenced": len(keys), "analysis_unavailable": missing,
        "destination_free_bytes": free,
        "same_volume": Path(db_path).stat().st_dev == target.stat().st_dev if db_path else None,
        "database_fits_estimate": db_bytes <= free,
        "with_analysis_fits_estimate": None if missing else db_bytes + size <= free,
    }


def estimate(parent: Path):
    with _reader(config.DB_PATH) as conn:
        return storage(conn, parent)


def _standalone(path):
    if path.is_symlink() or any(path.with_name(path.name + suffix).exists()
                                for suffix in ("-wal", "-shm", "-journal")):
        raise ValueError("Expected a standalone database.")


def _reader(path: Path, *, immutable=False):
    # Read a live store with WAL support. Only completed, journal-free
    # snapshots can use immutable mode, which avoids creating sidecars.
    if immutable:
        _standalone(path)
    uri = path.resolve(strict=True).as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri + ("&immutable=1" if immutable else ""), uri=True)
    conn.execute("PRAGMA trusted_schema=OFF")
    return closing(conn)


def _create_file(path):
    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
    return os.fdopen(fd, "wb")


def _sync_directory(path):
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _digest(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("Expected a regular snapshot file.")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _copy(source, target):
    if source.is_symlink() or not source.is_file():
        raise ValueError("Expected a regular file.")
    digest = hashlib.sha256()
    with source.open("rb") as src, _create_file(target) as dst:
        while data := src.read(1024 * 1024):
            dst.write(data)
            digest.update(data)
        dst.flush()
        os.fsync(dst.fileno())
    return digest.digest()


def _images(conn, directory, source=None):
    """Copy only referenced analysis JPEGs. Keep filenames out of the manifest."""
    from .images import jpeg_stream_status

    if source is not None:
        if source.is_symlink():
            raise ValueError("Expected a regular analysis directory.")
        directory.mkdir(mode=0o700)
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("Missing analysis directory.")
    digest = hashlib.sha256()
    size = metadata = 0
    for key in _image_keys(conn):
        target = directory / f"{key}.jpg"
        expected = _copy(source / target.name, target) if source is not None else None
        if target.is_symlink() or not target.is_file():
            raise ValueError("Expected a regular analysis image.")
        with target.open("rb") as stream:
            status = jpeg_stream_status(stream, 1024)
            if status not in ("ok", "metadata"):
                raise ValueError("Invalid analysis image.")
            metadata += status == "metadata"
            size += os.fstat(stream.fileno()).st_size
            stream.seek(0)
            actual = hashlib.file_digest(stream, "sha256").digest()
            if expected is not None and expected != actual:
                raise ValueError("Image verification failed.")
            digest.update(key.encode() + b"\0" + actual)
    if source is not None:
        _sync_directory(directory)
    return {"bytes": size, "with_metadata": metadata, "sha256": digest.hexdigest()}


def _inspect(folder, with_analysis, source=None):
    db_path = folder / "crumbs.db"
    checksum = _digest(db_path)
    with _reader(db_path, immutable=True) as conn:
        if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Database integrity check failed.")
        if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ValueError("Database reference check failed.")
        schema = migrations.version(conn)
        if not isinstance(schema, int) or schema <= 0:
            raise ValueError("Uninitialized archive.")
        photos = conn.execute("SELECT count(*) FROM media_items").fetchone()[0]
        analysis = _images(conn, folder / "analysis", source) if with_analysis else None
        return {"format": 1, "schema": schema, "photos": photos, "database_bytes": db_path.stat().st_size,
                "database_sha256": checksum, "analysis": analysis}


def _summary(folder, report):
    return {"snapshot": folder.name, "verified": True, "schema": report["schema"], "photos": report["photos"],
            "database_bytes": report["database_bytes"], "analysis_included": report["analysis"] is not None,
            "analysis_bytes": (report["analysis"] or {}).get("bytes", 0),
            "images_with_metadata": (report["analysis"] or {}).get("with_metadata", 0)}


def create(parent: Path, with_analysis=False):
    parent = parent.expanduser()
    if with_analysis:
        report = estimate(parent)
        if report["analysis_unavailable"]:
            raise ValueError("Missing analysis copies.")
        if report["analysis_bytes"] > report["destination_free_bytes"]:
            raise InsufficientSpace("The images alone exceed free space. Choose a larger backup destination.")
    with _reader(config.DB_PATH) as live:
        return _snapshot(live, parent, with_analysis)


def create_database(conn):
    """Snapshot the connected archive in the server's fixed backup directory."""
    parent = config.DATA_DIR.resolve() / "backups"
    if shutil.disk_usage(_volume(parent)).free < database_budget(_database_bytes(conn)):
        raise InsufficientSpace("Check server space before backing up.")
    return _snapshot(conn, parent, False)


def _snapshot(live, parent, with_analysis):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix=f"crumbs-{stamp}-", dir=parent))
    try:
        db_path = folder / "crumbs.db"
        with _create_file(db_path):
            pass
        live.execute("VACUUM main INTO ?", (str(db_path.resolve()),))
        with db_path.open("rb") as store:
            os.fsync(store.fileno())
        report = _inspect(folder, with_analysis, config.ANALYSIS_DIR)
        # The manifest is the completion marker. A crash before publication
        # leaves an incomplete folder which verify() will reject.
        with _create_file(folder / MANIFEST) as out:
            out.write((json.dumps(report, indent=2) + "\n").encode())
            out.flush()
            os.fsync(out.fileno())
        _sync_directory(folder)
        _sync_directory(parent)
        return _summary(folder, report)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def _manifest(folder):
    manifest = folder / MANIFEST
    if manifest.is_symlink() or not manifest.is_file() or manifest.stat().st_size > 4096:
        raise ValueError("Missing or invalid manifest.")
    report = json.loads(manifest.read_bytes())
    if not isinstance(report, dict) or report.get("format") != 1:
        raise ValueError("Unsupported backup.")
    return report


def verify(folder: Path):
    folder = folder.expanduser()
    report = _manifest(folder)
    actual = _inspect(folder, report.get("analysis") is not None)
    if actual != report:
        raise ValueError("Backup does not match its manifest.")
    return _summary(folder, actual)


def restore(folder: Path, destination: Path, *, analysis_from: Path | None = None):
    """Check a working copy on the destination volume before making it available."""
    folder = folder.expanduser().resolve(strict=True)
    destination = destination.expanduser()
    images = folder if analysis_from is None else analysis_from.expanduser().resolve(strict=True)
    if destination.exists() or destination.is_symlink():
        raise ValueError("Choose a new working directory outside the snapshot.")
    destination = destination.resolve()
    if destination.is_relative_to(folder) or destination.is_relative_to(images):
        raise ValueError("Choose a new working directory outside the snapshot.")
    report = _manifest(folder)
    source = folder / "crumbs.db"
    _standalone(source)
    if analysis_from is not None:
        donor = _manifest(images)
        if ("analysis" not in report or report["analysis"] is not None
                or not isinstance(donor.get("analysis"), dict) or donor.get("photos") != report.get("photos")):
            raise ValueError("Use a database-only backup and a matching image snapshot.")
        # _inspect enumerates the restored database's keys, in order. The image
        # manifest binds those keys to the JPEG bytes, even for equal-sized sets.
        report = {**report, "analysis": donor["analysis"]}
    analysis = report.get("analysis")
    if analysis is not None and not isinstance(analysis, dict):
        raise ValueError("Invalid analysis manifest.")
    with_analysis = analysis is not None
    image_bytes = analysis.get("bytes") if analysis is not None else 0
    if type(image_bytes) is not int or image_bytes < 0:
        raise ValueError("Invalid image size.")
    if source.stat().st_size + image_bytes > shutil.disk_usage(_volume(destination.parent)).free:
        raise InsufficientSpace("Restore exceeds free space. Choose a larger destination.")
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".crumbs-restore-", dir=destination.parent) as tmp:
        staged = Path(tmp)
        if _copy(source, staged / "crumbs.db").hex() != report.get("database_sha256"):
            raise ValueError("Database checksum mismatch.")
        if _inspect(staged, with_analysis, images / "analysis") != report:
            raise ValueError("Copy does not match the snapshot.")
        # Reserve a fresh directory exclusively, even if an empty one appeared
        # during verification. Publish the database last. Never merge folders.
        destination.mkdir(mode=0o700)
        if with_analysis:
            (staged / "analysis").rename(destination / "analysis")
        (staged / "crumbs.db").rename(destination / "crumbs.db")
        _sync_directory(destination)
        _sync_directory(destination.parent)
    result = {**_summary(folder, report), "restored": True}
    if analysis_from is not None:
        result["analysis_snapshot"] = images.name
    return result
