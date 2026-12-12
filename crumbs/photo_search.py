"""Local owner-only substring search across current photo evidence, including untimed photos."""
import json
import threading
import unicodedata

from . import descriptions

PAGE = 24
SCOPES = {"all", "caption", "text", "privacy", "ungrouped", "undated"}
SELECT = """
    SELECT m.id AS media_id,m.captured_local,m.captured_precision AS precision,
           (SELECT min(visit_id) FROM visit_media WHERE media_id=m.id) AS visit_id,
           c.labels_json,e.data_json,d.data_json AS description
    FROM media_items m
    LEFT JOIN current_classification c ON c.media_id=m.id
    LEFT JOIN current_extraction e ON e.media_id=m.id
    LEFT JOIN photo_descriptions d ON d.media_id=m.id AND d.model=? AND d.checkpoint=? AND d.created_by=?
"""
ORDER = " ORDER BY m.captured_local DESC,m.id DESC"


def folded(value):
    return unicodedata.normalize("NFKC", value).casefold()


def _date(row):
    stamp = row["captured_local"]
    return stamp[:10] if stamp and row["precision"] == "day" else stamp


def _fields(row):
    labels = json.loads(row["labels_json"] or "{}")
    extraction = json.loads(row["data_json"] or "{}")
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
        fields = _fields(row)
        scopes = {"all"}
        if "caption" in fields:
            scopes.add("caption")
        if "visible text" in fields:
            scopes.add("text")
        if "privacy cues" in fields:
            scopes.add("privacy")
        if row["visit_id"] is None:
            scopes.add("ungrouped")
        if "date" not in fields:
            scopes.add("undated")
        yield row["media_id"], scopes, folded("\n".join(fields.values()))


def _preview(row, terms):
    fields = _fields(row)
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
    return {k: row[k] for k in ("media_id", "precision", "visit_id")} | {
        "captured_local": _date(row), "category": fields.get("category"),
        "caption": fields.get("caption"), "snippets": snippets,
    }


class PhotoSearch:
    """One in-memory index per API instance. Release the previous version on any input change."""

    def __init__(self):
        self.lock = threading.Lock()
        self.version = None
        self.index = []

    def read(self, conn, params):
        if any(k not in ("q", "scope", "offset") or len(values) != 1 for k, values in params.items()):
            raise ValueError("Invalid photo filters")
        q = params.get("q", [""])[0]
        scope = params.get("scope", ["all"])[0]
        offset = int(params.get("offset", [0])[0])
        if scope not in SCOPES or not 0 <= offset < 2**63 or len(q) > 160:
            raise ValueError("Invalid photo filters")
        terms = list(dict.fromkeys(folded(q).split()))
        key = descriptions.active_key()
        conn.execute("SAVEPOINT photo_search")
        try:
            with self.lock:
                revisions = tuple(conn.execute("""SELECT dataset,revision FROM revisions WHERE dataset IN (
                    'media_items','visit_media','classifications','extractions','photo_descriptions') ORDER BY dataset"""))
                selectors = tuple(conn.execute("""SELECT sql FROM sqlite_temp_master
                    WHERE name IN ('current_classification','current_extraction') ORDER BY name"""))
                version = (conn, key, revisions, selectors)
                if self.version != version:
                    self.index = list(_index(conn, key))
                    self.version = version
                index = self.index
            found = [mid for mid, scopes, text in index if scope in scopes and all(t in text for t in terms)]
            ids = found[offset:offset + PAGE]
            rows = conn.execute(SELECT + " WHERE m.id IN (SELECT value FROM json_each(?))" + ORDER,
                                (*key, json.dumps(ids)))
            return {"items": [_preview(row, terms) for row in rows], "total": len(found), "offset": offset,
                    "previous": max(0, offset - PAGE) if offset else None,
                    "next": offset + PAGE if offset + PAGE < len(found) else None}
        finally:
            conn.execute("RELEASE photo_search")
