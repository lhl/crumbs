"""Owner photo annotations. Each append-only pass begins with a category."""
import json

CATEGORIES = ("sightseeing", "trip", "personal", "food", "other")
EVIDENCE = ("dish", "menu", "receipt", "sign", "storefront", "interior", "lodging",
            "landmark", "people", "nature", "document", "other")


class StaleLabel(Exception):
    """The user has already labeled the image in another tab or session."""


def read(conn, mid: int) -> dict:
    if not conn.execute("SELECT 1 FROM media_items WHERE id=?", (mid,)).fetchone():
        raise LookupError("no such photo")
    result = {"media_id": mid, "revision": 0, "category": None, "evidence": [], "dishes": [], "place": "",
              "visible_name": None, "evidence_complete": False}
    for row_id, field, value in conn.execute(
        """SELECT id, field, value FROM labels WHERE media_id=? AND source='user'
           AND field IN ('category','evidence','evidence_reviewed','dish','place','visible_name') ORDER BY id""", (mid,)
    ):
        result["revision"] = row_id
        if field == "category":
            result.update(category=value, evidence=[], dishes=[], place="", visible_name=None, evidence_complete=False)
        elif field == "evidence_reviewed":
            result["evidence_complete"] = set(EVIDENCE) <= set(json.loads(value))
        elif field in ("place", "visible_name"):
            result[field] = value
        else:
            result["evidence" if field == "evidence" else "dishes"].append(value)
    return result


def _text(value) -> str:
    if type(value) is not str or len(value) > 250 or not value.isprintable():
        raise ValueError("use plain text of at most 250 characters per label")
    return value.strip()


def _values(data: dict, key: str) -> list[str]:
    values = data.get(key, [])
    if type(values) is not list or len(values) > 64:
        raise ValueError("expected a list of at most 64 labels")
    clean = [_text(v) for v in values]
    if not all(clean):
        raise ValueError("empty label")
    return list(dict.fromkeys(v.lower() if key == "evidence" else v for v in clean))


def form(conn, mid: int | None, after: int | None = None) -> dict:
    """Present a photo without model fields. Sample by hash independently of predictions."""
    if mid is None:
        last = ""
        if after is not None:
            row = conn.execute("SELECT content_hash FROM media_items WHERE id=?", (after,)).fetchone()
            if row is None:
                raise LookupError("no such photo")
            last = row[0]
        row = conn.execute(
            """SELECT m.id FROM media_items m WHERE m.content_hash>? AND NOT EXISTS
               (SELECT 1 FROM labels l WHERE l.media_id=m.id AND l.source='user' AND l.field='category')
               ORDER BY m.content_hash LIMIT 1""", (last,)
        ).fetchone()
        mid = row[0] if row else None
    return {"item": read(conn, mid) if mid is not None else None, "categories": CATEGORIES, "evidence": EVIDENCE,
            "labeled": conn.execute("SELECT COUNT(DISTINCT media_id) FROM labels "
                                    "WHERE field='category' AND source='user'").fetchone()[0],
            "total": conn.execute("SELECT COUNT(*) FROM media_items").fetchone()[0]}


def save(conn, mid: int, data: dict, *, method: str = "assisted") -> dict:
    if type(mid) is not int or not 0 < mid < 2**63:
        raise ValueError("invalid photo id")
    if type(data.get("revision")) is not int or data["revision"] < 0:
        raise ValueError("missing or invalid label revision")
    if data.get("category") not in CATEGORIES:
        raise ValueError("choose a category")
    if method not in ("sample", "viewer", "assisted") or (method == "sample" and data["revision"]):
        raise ValueError("invalid collection method")
    fields = [("category", data["category"])]
    fields.extend(("evidence", v) for v in _values(data, "evidence"))
    if type(data.get("evidence_complete", False)) is not bool:
        raise ValueError("invalid evidence review")
    if data.get("evidence_complete"):
        # A later expansion of the vocabulary must not invent new negatives.
        fields.append(("evidence_reviewed", json.dumps(EVIDENCE)))
    fields.extend(("dish", v) for v in _values(data, "dishes"))
    if place := _text(data.get("place", "")):
        fields.append(("place", place))
    if data.get("visible_name") is not None:
        from .names import normalize

        name = _text(data["visible_name"])
        if data["visible_name"] and not normalize(name):
            raise ValueError("Enter a legible name or mark it absent.")
        fields.append(("visible_name", name))
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if read(conn, mid)["revision"] != data["revision"]:
            raise StaleLabel
        conn.executemany(
            "INSERT INTO labels (media_id, field, value, source, method) VALUES (?, ?, ?, 'user', ?)",
            [(mid, key, value, method) for key, value in fields],
        )
        return read(conn, mid)
