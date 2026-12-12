"""Owner photo search over current evidence, including untimed photos."""
import json
import re
import threading

from . import bursts, descriptions, embed, extract, text_encoder, videos
from .names import folded

PAGE = 24
SCOPES = {"all", "caption", "text", "privacy", "ungrouped", "undated", "date-only", "no-offset", "estimated",
          "adjusted", "recurring", "uncertain", "recovered"}
SELECT = """
    SELECT m.id AS media_id,m.captured_local,m.captured_precision AS precision,
           m.captured_at_source AS time_source,
           (SELECT offset_min FROM current_media_time WHERE media_id=m.id) AS offset_min,
           (SELECT tz_source FROM current_media_time WHERE media_id=m.id) AS tz_source,
           EXISTS(SELECT 1 FROM current_clock_edits u WHERE u.media_id=m.id
                  AND u.offset_min IS NOT NULL) AS saved_offset,
           (SELECT min(visit_id) FROM visit_media WHERE media_id=m.id) AS visit_id,
           c.labels_json,c.recovered_prefix,e.data_json,d.data_json AS description
    FROM media_items m
    LEFT JOIN current_classification c ON c.media_id=m.id
    LEFT JOIN current_extraction e ON e.media_id=m.id
    LEFT JOIN photo_descriptions d ON d.media_id=m.id AND d.model=? AND d.checkpoint=? AND d.created_by=?
"""
ORDER = " ORDER BY m.captured_local DESC,m.id DESC"


def visual_hits(conn, query, area, window, limit):
    """Compact evidence for owner Ask. Only return matched visual fields from grouped photos."""
    from .ask import _in_scope

    terms = set(folded(query).split())
    hits = []
    # A left join to the production view can scan the whole model for each photo.
    # Look up the active classification by its indexed media ID instead.
    rows = conn.execute("""
        SELECT v.id, v.center_lat, v.center_lon, m.id AS media_id, m.captured_local AS started_at,
               (SELECT json_extract(labels_json,'$.category')
                FROM current_classification WHERE media_id=m.id) AS category, d.data_json
        FROM media_items m CROSS JOIN visit_media vm ON vm.media_id=m.id
        JOIN visits v ON v.id=vm.visit_id
        LEFT JOIN photo_descriptions d ON d.media_id=m.id AND d.model=? AND d.checkpoint=? AND d.created_by=?
        ORDER BY m.captured_local DESC,m.id DESC""", descriptions.active_key())
    for row in rows:
        if not _in_scope(row, area, window):
            continue
        description = json.loads(row["data_json"]) if row["data_json"] else {}
        fields = {"category": row["category"]}
        for key in ("caption", "subjects", "dishes_visible", "setting", "serving", "text_kinds", "lodging", "transport"):
            if value := description.get(key):
                fields[key] = " · ".join(value) if isinstance(value, list) else value
        missing = terms.copy()
        matches = {}
        for key, label in fields.items():
            if not label:
                continue
            label = label.replace("_", " ")
            normalized = folded(label)
            found = {term for term in missing if term in normalized}
            if found:
                matches[key] = label
                missing -= found
        if missing or not matches:
            continue
        hits.append({"photo_id": row["media_id"], "visit_id": row["id"],
                     "date": (row["started_at"] or "")[:10] or None, "visual_clues": matches})
        if len(hits) == limit:
            break
    return hits


def _date(row):
    stamp = row["captured_local"]
    return stamp[:10] if stamp and row["precision"] == "day" else stamp


def _fields(row, extraction):
    labels = json.loads(row["labels_json"] or "{}")
    description = json.loads(row["description"] or "{}")
    fields = {
        "date": _date(row),
        "category": labels.get("category"),
        "evidence": " · ".join(labels.get("evidence_types") or []).replace("_", " "),
        "caption": description.get("caption"),
        "place text": " · ".join(x["name"] for x in extraction.get("place_name_candidates") or []),
    }
    for dish in extraction.get("dish_candidates") or []:
        kind = {"read_on_menu": "menu", "read_on_receipt": "receipt", "seen": "visible dish"}.get(dish.get("basis"), "dish")
        fields[kind] = (fields[kind] + " · " if kind in fields else "") + dish["name"]
    fields["visible text"] = extraction.get("visible_text")
    for field in ("subjects", "dishes_visible", "cuisine", "meal_cue", "setting", "serving", "text_kinds",
                  "lodging", "transport", "service_number", "privacy_cues"):
        if value := description.get(field):
            fields[field.replace("_", " ")] = (" · ".join(value) if isinstance(value, list) else value).replace("_", " ")
    return {k: v for k, v in fields.items() if v and v.strip()}


def _index(conn, key):
    for row in conn.execute(SELECT + ORDER, key):
        reading = json.loads(row["data_json"] or "{}")
        fields = _fields(row, reading)
        scopes = {"all"}
        if extract.uncertain_reading(reading):
            scopes.add("uncertain")
        if row["recovered_prefix"]:
            scopes.add("recovered")
        if "caption" in fields:
            scopes.add("caption")
        if "visible text" in fields:
            scopes.add("text")
        if "privacy cues" in fields:
            scopes.add("privacy")
        if row["visit_id"] is None:
            scopes.add("ungrouped")
        if row["saved_offset"]:
            scopes.add("adjusted")
        if "date" not in fields:
            scopes.add("undated")
        elif row["precision"] == "day":
            scopes.add("date-only")
        elif row["precision"] == "second":
            if row["offset_min"] is None:
                scopes.add("no-offset")
            elif row["tz_source"] not in ("owner", "exif-offset"):
                scopes.add("estimated")
        yield row["media_id"], scopes, folded("\n".join(fields.values()))


def _photo(row):
    return {k: row[k] for k in ("media_id", "precision", "time_source", "visit_id")} | {
        "captured_local": _date(row),
        "saved_offset": bool(row["saved_offset"]),
        "offset_min": row["offset_min"] if row["precision"] == "second" else None,
        "tz_source": row["tz_source"] if row["precision"] == "second" else None,
    }


def _preview(row, terms):
    reading = json.loads(row["data_json"] or "{}")
    fields = _fields(row, reading)
    snippets = []
    for label, value in fields.items():
        if label in {"date", "category", "caption"}:
            continue
        text = " ".join(value.split())
        normalized = folded(text)
        hits = [normalized.find(term) for term in terms if term in normalized]
        if terms and not hits:
            continue
        start = max(0, min(hits, default=0) - 30)
        snippets.append({"field": label, "value": ("…" if start else "") + text[start:start + 128]
                         + ("…" if len(text) > start + 128 else "")})
        if len(snippets) == 2:
            break
    return _photo(row) | {
        "category": fields.get("category"),
        **({"classification_recovered": True} if row["recovered_prefix"] else {}),
        **({"uncertain_reading": True} if extract.uncertain_reading(reading) else {}),
        "caption": fields.get("caption"), "snippets": snippets,
    }


def _page(conn, key, terms, ids, groups):
    needed = set(ids)
    for mid in ids:
        if mid in groups:
            needed.update(groups[mid].media)
    rows = {r["media_id"]: r for r in conn.execute(
        SELECT + " WHERE m.id IN (SELECT value FROM json_each(?))", (*key, json.dumps(list(needed))))}
    clips = [r[0] for r in conn.execute("""SELECT video_id FROM live_photo_pairs
        WHERE media_id IN (SELECT value FROM json_each(?))""", (json.dumps(list(needed)),))]
    paired = {v["paired_photo"]["media_id"]: v for v in videos.summaries(conn, clips)}
    for mid in ids:
        item = _preview(rows[mid], terms)
        if group := groups.get(mid):
            item["burst"] = {"minimum": group.minimum, "photos": [
                _photo(rows[i]) | {"category": item["category"]} for i in group.media]}
        if paired:
            members = group.media if group else (mid,)
            if matches := [paired[i] for i in members if i in paired]:
                item["paired_videos"] = matches
        yield item


class RelatedUnavailable(Exception):
    """An optional model or index is unavailable on this server."""


def _related_available(conn):
    return bool(conn.execute("SELECT 1 FROM photo_text_vectors LIMIT 1").fetchone()) and text_encoder.installed()


class PhotoSearch:
    """One in-memory index per API instance. Release the previous version on any input change."""

    def __init__(self):
        self.lock = threading.Lock()
        self.version = None
        self.index = []
        self.burst_version = None
        self.bursts = []
        self.related_lock = threading.Lock()
        self.encoder = self.catalog = self.catalog_version = None
        self.dish_version = None
        self.dishes = []

    def _recurring(self, conn, key, version, q, dish, offset, period, trip):
        from . import recurring

        if self.dish_version != version:
            self.dishes = recurring.collect(conn)
            self.dish_version = version
        matches, title = recurring.scope(conn, recurring.matching(self.dishes, q), period, trip)
        selected = None
        if dish:
            choice = next((d for d in matches if d.summary()["id"] == dish), None)
            if choice is None:
                raise LookupError("Dish no longer in this selection")
            selected = choice.summary()
            total = len(choice.readings)
            hits = [(selected, r) for r in choice.readings[offset:offset + PAGE]]
        else:
            total = len(matches)
            hits = [(d.summary(), d.readings[0]) for d in matches[offset:offset + PAGE]]
        ids = [r.media_id for _, r in hits]
        items = list(_page(conn, key, [], ids, {}))
        for photo, (summary, reading) in zip(items, hits, strict=True):
            photo["dish"] = summary
            photo["caption"] = None
            photo["snippets"] = [{"field": "visible dish", "value": reading.value}] if selected else []
        return {"items": items, "total": total, "matched": total, "selected_dish": selected, "trip_name": title,
                "related_available": _related_available(conn), "offset": offset,
                "previous": max(0, offset - PAGE) if offset else None,
                "next": offset + PAGE if offset + PAGE < total else None}

    def _related(self, conn, q):
        from . import text_index

        # Serialize model initialization and queries separately from literal search.
        with self.related_lock:
            if not _related_available(conn):
                raise RelatedUnavailable
            try:
                if self.encoder is None:
                    self.encoder = text_index.QueryEncoder()
                query = self.encoder.get(conn, q)
                conn.execute("SAVEPOINT related_photos")
                try:
                    version = (conn, text_index.revision(conn), query.key)
                    if self.catalog is None or self.catalog_version != version:
                        self.catalog = text_index.Catalog(conn, query.key)
                        self.catalog_version = version
                    report = self.catalog.rank(query)
                    hits = report.pop("items")
                    ids = [r["media_id"] for r in hits]
                    items = list(_page(conn, descriptions.active_key(), [], ids, {}))
                    for photo, hit in zip(items, hits, strict=True):
                        photo["related"] = {k: v for k, v in hit.items() if k != "media_id"}
                        # A generic preview could highlight an unrelated reading.
                        photo["snippets"] = []
                        photo["caption"] = None
                    return {"items": items, "total": len(items), "matched": len(items), "offset": 0,
                            "previous": None, "next": None, "related": report, "related_available": True}
                finally:
                    conn.execute("RELEASE related_photos")
            except ValueError:
                raise RelatedUnavailable from None

    def _bursts(self, conn, key, version):
        revisions = tuple(conn.execute("""SELECT dataset,revision FROM revisions WHERE dataset IN (
            'visits','moments','moment_media','moment_snapshot','labels','embeddings')
            ORDER BY dataset"""))
        version = (version, embed.MODEL_LABEL, revisions)
        if self.burst_version != version:
            self.bursts = list(bursts.find(conn, key))
            self.burst_version = version
        return self.bursts

    def read(self, conn, params):
        keys = {"q", "scope", "offset", "grouped"}
        if params.get("scope") == ["recurring"]:
            keys.update(("dish", "period", "trip"))
        if any(k not in keys or len(values) != 1 for k, values in params.items()):
            raise ValueError("Invalid photo filters")
        q = params.get("q", [""])[0]
        scope = params.get("scope", ["all"])[0]
        grouped = params.get("grouped", ["0"])[0]
        offset = int(params.get("offset", [0])[0])
        dish = params.get("dish", [None])[0]
        if dish is not None and not re.fullmatch("[0-9a-f]{64}", dish):
            raise ValueError("Invalid recurring dish selection")
        if scope == "recurring" and grouped != "0":
            raise ValueError("Use recurring dishes without burst grouping")
        if scope == "related":
            if not q.strip() or max(len(q), len(folded(q))) > 160 or grouped != "0" or offset != 0:
                raise ValueError("Enter a short phrase without grouping or pagination")
            return self._related(conn, q)
        if scope not in SCOPES or grouped not in ("0", "1") or not 0 <= offset < 2**63 or len(q) > 160:
            raise ValueError("Invalid photo filters")
        terms = list(dict.fromkeys(folded(q).split()))
        key = descriptions.active_key()
        conn.execute("SAVEPOINT photo_search")
        try:
            with self.lock:
                revisions = tuple(conn.execute("""SELECT dataset,revision FROM revisions WHERE dataset IN (
                    'media_items','tz_estimates','photo_clock_edits','visit_media','classifications',
                    'extractions','photo_descriptions')
                    ORDER BY dataset"""))
                selectors = tuple(conn.execute("""SELECT sql FROM sqlite_temp_master
                    WHERE name IN ('current_classification','current_extraction') ORDER BY name"""))
                version = (conn, key, revisions, selectors)
                if scope == "recurring":
                    return self._recurring(conn, key, version, q, dish, offset,
                                           params.get("period", [""])[0], params.get("trip", [None])[0])
                if self.version != version:
                    self.index = list(_index(conn, key))
                    self.version = version
                index = self.index
                similar = self._bursts(conn, key, version) if grouped == "1" else []
            found = [mid for mid, scopes, text in index if scope in scopes and all(t in text for t in terms)]
            matched = len(found)
            groups = {}
            if similar:
                found, groups = bursts.collapse(found, similar)
            ids = found[offset:offset + PAGE]
            return {"items": list(_page(conn, key, terms, ids, groups)), "total": len(found),
                    "related_available": _related_available(conn),
                    "matched": matched, "offset": offset,
                    "previous": max(0, offset - PAGE) if offset else None,
                    "next": offset + PAGE if offset + PAGE < len(found) else None}
        finally:
            conn.execute("RELEASE photo_search")
