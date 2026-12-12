"""Owner photo annotations. Each append-only pass begins with a category."""

CATEGORIES = ("sightseeing", "trip", "personal", "food", "other")
EVIDENCE = ("dish", "menu", "receipt", "sign", "storefront", "interior", "lodging",
            "landmark", "people", "nature", "document", "other")


class StaleLabel(Exception):
    """The user has already labeled the image in another tab or session."""


def read(conn, mid: int) -> dict:
    if not conn.execute("SELECT 1 FROM media_items WHERE id=?", (mid,)).fetchone():
        raise LookupError("no such photo")
    result = {"media_id": mid, "revision": 0, "category": None, "evidence": [], "dishes": [], "place": ""}
    for row_id, field, value in conn.execute(
        """SELECT id, field, value FROM labels WHERE media_id=? AND source='user'
           AND field IN ('category','evidence','dish','place') ORDER BY id""", (mid,)
    ):
        result["revision"] = row_id
        if field == "category":
            result.update(category=value, evidence=[], dishes=[], place="")
        elif field == "place":
            result["place"] = value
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


def save(conn, mid: int, data: dict) -> dict:
    if type(mid) is not int or not 0 < mid < 2**63:
        raise ValueError("invalid photo id")
    if type(data.get("revision")) is not int or data["revision"] < 0:
        raise ValueError("missing or invalid label revision")
    if data.get("category") not in CATEGORIES:
        raise ValueError("choose a category")
    fields = [("category", data["category"])]
    fields.extend(("evidence", v) for v in _values(data, "evidence"))
    fields.extend(("dish", v) for v in _values(data, "dishes"))
    if place := _text(data.get("place", "")):
        fields.append(("place", place))
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if read(conn, mid)["revision"] != data["revision"]:
            raise StaleLabel
        conn.executemany(
            "INSERT INTO labels (media_id, field, value, source) VALUES (?, ?, ?, 'user')",
            [(mid, key, value) for key, value in fields],
        )
        return read(conn, mid)
