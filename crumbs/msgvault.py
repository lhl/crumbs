"""Select booking email locally before reading any MIME. Never run a mail client."""

from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import hmac
import json
from pathlib import Path
import re
import sqlite3
import unicodedata
import zlib

from . import itinerary, mail_reservations


def _fold(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _rules(path):
    try:
        with Path(path).expanduser().open("rb") as file:
            data = file.read(65537)
        records = json.loads(data)
        if len(data) > 65536 or not isinstance(records, list) or not 1 <= len(records) <= 64:
            raise ValueError
        rules = []
        for record in records:
            if not isinstance(record, dict) or set(record) != {"domain", "subject"}:
                raise ValueError
            domain = record["domain"].strip().lower()
            subject = _fold(record["subject"])
            if (not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", domain)
                    or not 3 <= len(subject) <= 120 or not subject.isprintable()
                    or (domain, subject) in rules):
                raise ValueError
            rules.append((domain, subject))
        return rules
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        raise ValueError("Use a local JSON list of exact sender domains and subject phrases. See docs/msgvault.md.") from None


def _key(secret, *parts):
    return hmac.digest(secret, json.dumps(["msgvault", *parts], separators=(",", ":")).encode(), "sha256").hex()


def _mime(db, mid):
    cap = mail_reservations.MAX_BYTES
    row = db.execute("""SELECT raw_data,compression FROM message_raw
        WHERE message_id=? AND raw_format='mime' AND encryption_version=0
        AND typeof(raw_data)='blob' AND length(raw_data) BETWEEN 1 AND ?""", (mid, cap)).fetchone()
    if not row:
        raise ValueError
    raw, compression = row
    if compression in (None, "", "none"):
        return raw
    if compression != "zlib":
        raise ValueError
    decoder = zlib.decompressobj()
    payload = decoder.decompress(raw, cap+1)
    if not decoder.eof or decoder.unused_data or len(payload) > cap:
        raise ValueError
    return payload


def _sent(value):
    if not isinstance(value, str):
        raise ValueError
    instant = datetime.fromisoformat(value)
    if instant.tzinfo is None:
        raise ValueError
    return instant.astimezone(timezone.utc).replace(tzinfo=None).isoformat(" ", timespec="microseconds")


def _collect(db, secret, rules, stats):
    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("BEGIN")
    required = {"messages", "participants", "archive_metadata", "message_raw"}
    if not required <= {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}:
        raise ValueError
    uid, = db.execute("SELECT value FROM archive_metadata WHERE key='archive_uid'").fetchone()
    if not isinstance(uid, str) or not 1 <= len(uid) <= 128:
        raise ValueError
    vault = _key(secret, "vault", uid)
    domains = list({domain for domain, _ in rules})
    candidates = db.execute("""
        SELECT m.id,m.source_id,m.sent_at,lower(p.domain),m.subject
        FROM messages m JOIN participants p ON m.sender_id=p.id
        WHERE m.message_type='email' AND m.is_from_me=0 AND m.draft_authored=0
          AND m.is_forwarded=0 AND m.deleted_at IS NULL AND m.deleted_from_source_at IS NULL
          AND lower(p.domain) IN (SELECT value FROM json_each(?))
          AND length(m.subject) BETWEEN 1 AND 2048
        ORDER BY m.id""", (json.dumps(domains),))
    observations = []
    for mid, account, stamp, domain, subject in candidates:
        if not isinstance(subject, str):
            continue
        folded = _fold(subject)
        match = next((i for i, (sender, phrase) in enumerate(rules, 1)
                      if sender == domain and phrase in folded), None)
        if not match:
            continue
        stats["matched"] += 1
        stats["by_rule"][match-1] += 1
        try:
            revised = _sent(stamp)
            records = mail_reservations.read(_mime(db, mid))
        except (ValueError, OverflowError, zlib.error):
            stats["unreadable"] += 1
            continue
        if not records:
            stats["no_markup"] += 1
        for i, record in enumerate(records):
            # A reused reference can cover several legs or get recycled years later.
            # Only update the same service on the same day at the same provider.
            scope = (vault, account, domain, record.kind, record.start[:10], record.flight,
                     record.origin, record.destination, record.name)
            ref = ("reservation", record.reference) if record.reference else ("message", mid, i)
            key = _key(secret, "plan", scope, ref)
            row = (key, 0, revised, *record.fields(), None, None)
            observations.append((row, mid, match, _key(secret, "rule", rules[match-1]), record.train))
    return vault, observations


def import_mail(conn, path, rules_path, *, dry_run=False):
    """Keep one incoming message reference per version and no sender, subject, text or booking ID."""
    rules = _rules(rules_path)
    stats = {"matched": 0, "by_rule": [0] * len(rules), "unreadable": 0, "no_markup": 0,
             "new_versions": 0, "duplicates": 0, "train_backfills": 0, "dry_run": dry_run}
    secret = conn.execute("SELECT archive_key FROM import_control").fetchone()[0]
    try:
        source = Path(path).expanduser()
        if source.is_symlink() or not source.is_file():
            raise ValueError
        with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            vault, observations = _collect(db, secret, rules, stats)
    except (sqlite3.Error, OSError, TypeError, ValueError, OverflowError):
        raise ValueError("Cannot read this local msgvault archive. Check the path and schema version.") from None
    stats["kinds"] = dict(Counter(row[3] for row, *_ in observations))
    with conn:
        conn.execute("BEGIN" if dry_run else "BEGIN IMMEDIATE")
        pending = {}
        backfill = {}
        for row, mid, rule, rule_key, train in observations:
            version = row[:3]
            previous = conn.execute("""SELECT kind,status,starts_at,ends_at,time_kind,starts_utc,ends_utc,
                       name,flight_number,origin,destination,lat,lon,id FROM itinerary_observations
                       WHERE provider='msgvault' AND event_key=? AND sequence=? AND revised_utc=?""", version).fetchone()
            if previous or version in pending:
                prior = previous[:-1] if previous else pending[version][0][3:]
                if prior != row[3:]:
                    raise ValueError("Conflicting reservation versions. Check the selected messages and rules.")
                if train:
                    if previous:
                        plan = previous[-1]
                        source = conn.execute("""SELECT message_id,departure_station,arrival_station,train_number
                                FROM mail_references WHERE plan_id=? AND vault_key=?""", (plan, vault)).fetchone()
                        recorded = source[1:] if source and source[1] else backfill.get(plan)
                        if not recorded and source and source[0] == mid:
                            backfill[plan] = train
                    else:
                        recorded = pending[version][-1]
                    if recorded and train != recorded:
                        raise ValueError("Conflicting train reservations at the same revision time.")
                stats["duplicates"] += 1
                continue
            pending[version] = (row, mid, rule, rule_key, train)
        stats["new_versions"] = len(pending)
        stats["train_backfills"] = len(backfill)
        if dry_run:
            return stats
        for plan, details in backfill.items():
            conn.execute("""UPDATE mail_references SET departure_station=?,arrival_station=?,train_number=?
                            WHERE plan_id=? AND departure_station IS NULL""", (*details, plan))
        if not pending:
            return stats
        source_ref = _key(secret, "selection", vault, rules)
        batch = conn.execute("""INSERT INTO source_imports(kind,scope,source_ref)
                                 VALUES('msgvault','structured reservations',?)""", (source_ref,)).lastrowid
        for row, mid, rule, rule_key, train in pending.values():
            plan = itinerary.insert_plan(conn, "msgvault", row, batch)
            conn.execute("""INSERT INTO mail_references(plan_id,vault_key,message_id,rule_number,rule_key,
                            departure_station,arrival_station,train_number)
                            VALUES (?,?,?,?,?,?,?,?)""", (plan, vault, mid, rule, rule_key, *(train or (None, None, None))))
    return stats
