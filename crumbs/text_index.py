"""An optional owner index for related dish terms and captions.

The persisted vectors contain no copy of a phrase. A result always
requires its original photo and a currently selected matching reading.
"""
from collections import defaultdict
import hashlib
import json
from typing import NamedTuple

import numpy as np

from . import descriptions, extract, runs, text_encoder
from .names import folded

ALGO = "text-v1(dishes,captions,nfkc,casefold)"
LIMIT = 24


class Reading(NamedTuple):
    media_id: int
    field: str
    value: str
    source: str
    uncertain_reading: bool = False

    def summary(self):
        return {"media_id": self.media_id, "field": self.field, "value": self.value, "source": self.source,
                **({"uncertain_reading": True} if self.uncertain_reading else {})}


def _readings(conn):
    kinds = {"read_on_menu": "menu", "read_on_receipt": "receipt", "seen": "visible dish"}
    for mid, payload in conn.execute("SELECT media_id,data_json FROM current_extraction ORDER BY media_id"):
        data = json.loads(payload)
        uncertain = extract.uncertain_reading(data)
        for dish in data.get("dish_candidates") or []:
            yield Reading(mid, kinds.get(dish.get("basis"), "dish"), dish.get("name"), "extraction", uncertain)
    for mid, payload in conn.execute("""
            SELECT media_id,data_json FROM photo_descriptions
            WHERE model=? AND checkpoint=? AND created_by=? ORDER BY media_id""", descriptions.active_key()):
        item = json.loads(payload)
        if item.get("caption"):
            yield Reading(mid, "caption", item["caption"], "description")
        for value in item.get("dishes_visible") or []:
            yield Reading(mid, "visible dish", value, "description")


def _inventory(conn):
    terms = {}
    examples = defaultdict(list)
    for r in _readings(conn):
        if not isinstance(r.value, str) or not (text := " ".join(r.value.split())):
            continue
        term = folded(text)
        digest = hashlib.sha256(term.encode()).digest()
        terms[digest] = term
        examples[r.media_id, digest].append(r._replace(value=text))
    return terms, examples


def revision(conn):
    datasets = tuple(map(tuple, conn.execute("""SELECT dataset,revision FROM revisions
        WHERE dataset IN ('media_items','extractions','photo_descriptions','photo_text_vectors',
                          'recurring_text_vectors')
        ORDER BY dataset""")))
    active = conn.execute("SELECT sql FROM sqlite_temp_master WHERE name='current_extraction'").fetchone()
    return datasets, active[0] if active else None, descriptions.active_key()


def _valid(data, dim):
    return ((dim is None or len(data) == 4 * dim)
            and abs(float(np.linalg.norm(np.frombuffer(data, dtype="<f4"))) - 1) < 1e-4)


def _recurring(conn, terms, examples, current, encoder):
    """Anchor one query-side vector to a supporting photo for each repeated term."""
    photos = defaultdict(list)
    for mid, key in examples:
        photos[key].append(mid)
    needed = {key: min(mids) for key, mids in photos.items() if len(mids) > 1 and len(terms[key]) <= 160}
    obsolete = []
    for mid, key, data in conn.execute("SELECT media_id,digest,vector FROM recurring_text_vectors"):
        if key in needed and (mid, key) in current and _valid(data, encoder.dimension):
            del needed[key]
        else:
            obsolete.append((key,))
    return needed, obsolete


def _snapshot(conn, encoder):
    conn.execute("SAVEPOINT text_snapshot")
    try:
        version = revision(conn)
        terms, examples = _inventory(conn)
        current, obsolete, vectors = set(), [], {}
        for mid, key, model, algo, data in conn.execute(
                "SELECT media_id,digest,encoder,created_by,vector FROM photo_text_vectors"):
            if model == encoder.key and algo == ALGO and key in terms and _valid(data, encoder.dimension):
                vectors[key] = data
                if (mid, key) in examples:
                    current.add((mid, key))
                    continue
            obsolete.append((mid, key))
        recurring = _recurring(conn, terms, examples, current, encoder)
        return version, terms, examples.keys() - current, obsolete, vectors, recurring
    finally:
        conn.execute("RELEASE text_snapshot")


def build(conn):
    """Encode missing distinct phrases outside the write lock, then publish once."""
    encoder = text_encoder.Encoder()
    version, terms, missing, obsolete, vectors, (repeats, expired) = _snapshot(conn, encoder)
    needed = sorted(terms.keys() - vectors.keys())
    for i in range(0, len(needed), 512):
        keys = needed[i:i + 512]
        values = encoder.encode([terms[k] for k in keys])
        if encoder.dimension is not None and values.shape[1] != encoder.dimension:
            raise ValueError("Unexpected text embedding dimensions")
        for key, vector in zip(keys, values, strict=True):
            vectors[key] = vector.astype("<f4", copy=False).tobytes()
    if len({len(v) for v in vectors.values()}) > 1:
        raise ValueError("Inconsistent text embedding sizes")
    # Use exactly the same prompt and one-phrase batch as a live search.
    # Padding a mixed batch can change lower ranks with reduced precision.
    prepared = {}
    for key in repeats:
        data = encoder.encode([terms[key]], query=True)[0].astype("<f4", copy=False).tobytes()
        if len(data) != len(vectors[key]):
            raise ValueError("Query and document dimensions differ")
        prepared[key] = data
    with runs.atomic(conn) as batch:
        if revision(batch) != version:
            raise ValueError("Photo readings or text index changed. Run index-text again.")
        with runs.run(batch, "index-text", ALGO, {"encoder": encoder.key}) as run:
            batch.executemany("DELETE FROM recurring_text_vectors WHERE digest=?", expired)
            batch.executemany("DELETE FROM photo_text_vectors WHERE media_id=? AND digest=?", obsolete)
            batch.executemany("""INSERT INTO photo_text_vectors
                (media_id,digest,encoder,dim,vector,created_by,run_id) VALUES (?,?,?,?,?,?,?)""",
                              ((mid, key, encoder.key, len(vectors[key]) // 4, vectors[key], ALGO, run.id)
                               for mid, key in sorted(missing)))
            batch.executemany("""INSERT INTO recurring_text_vectors
                (media_id,digest,vector,run_id) VALUES (?,?,?,?)""",
                              ((mid, key, prepared[key], run.id) for key, mid in repeats.items()))
            run.stats = {"distinct_terms": len(terms), "encoded": len(needed),
                         "written": len(missing), "removed": len(obsolete),
                         "recurring_encoded": len(prepared), "recurring_removed": len(expired)}
    return run.stats


class Query(NamedTuple):
    phrase: str
    key: str
    vector: np.ndarray


class QueryEncoder:
    """Reuse a recurring source phrase without importing the model runtime."""
    def __init__(self):
        self.model = None
        self.keys = None

    def get(self, conn, phrase):
        phrase = folded(" ".join(phrase.split()))
        if not phrase or len(phrase) > 160:
            raise ValueError("Enter a short phrase for related photos")
        row = conn.execute("""
            SELECT v.encoder,v.dim,r.vector FROM recurring_text_vectors r
            JOIN photo_text_vectors v USING(media_id,digest)
            WHERE r.digest=? AND v.created_by=?""", (hashlib.sha256(phrase.encode()).digest(), ALGO)).fetchone()
        if row and _valid(row[2], row[1]):
            if self.keys is None and text_encoder.installed():
                self.keys = set(text_encoder.fingerprints(text_encoder.directory().resolve()).values())
            if self.keys and row[0] in self.keys:
                return Query(phrase, row[0], np.frombuffer(row[2], dtype="<f4"))
        if self.model is None:
            self.model = text_encoder.Encoder()
            self.keys = {self.model.key}
        return Query(phrase, self.model.key, self.model.encode([phrase], query=True)[0])


class Catalog:
    """Current, indexed readings for the loaded encoder only. Use within a read snapshot."""
    def __init__(self, conn, encoder_key):
        self.encoder_key = encoder_key
        terms, examples = _inventory(conn)
        self.expected = len(examples)
        self.indexed = 0
        self.examples = defaultdict(list)
        vectors = {}
        for mid, key, model, algo, blob in conn.execute("""
                SELECT media_id,digest,encoder,created_by,vector FROM photo_text_vectors
                ORDER BY media_id"""):
            if model != encoder_key or algo != ALGO:
                raise ValueError("Local text model and index differ. Run index-text with this model.")
            if (mid, key) not in examples:
                continue
            self.indexed += 1
            self.examples[key].extend(examples[mid, key])
            vectors.setdefault(key, blob)
        self.keys = sorted(vectors, key=terms.__getitem__)
        self.terms = [terms[key] for key in self.keys]
        if self.keys:
            if len({len(v) for v in vectors.values()}) != 1:
                raise ValueError("Inconsistent text embedding sizes. Run index-text again.")
            data = np.frombuffer(b"".join(vectors[k] for k in self.keys), dtype="<f4")
            self.matrix = text_encoder.normalize(data.reshape(len(vectors), -1), len(vectors))

    def rank(self, query):
        """Show each phrase and photo at most once. Exact text has its own search."""
        phrase, key, vector = query
        if key != self.encoder_key:
            raise ValueError("Local text model and index differ. Run index-text with this model.")
        items = []
        if self.keys:
            if len(vector) != self.matrix.shape[1]:
                raise ValueError("Local text model and index dimensions differ")
            scores = self.matrix @ vector
            used = set()
            words = phrase.split()
            for i in np.argsort(-scores, kind="stable"):
                if all(word in self.terms[i] for word in words):
                    continue
                rows = self.examples[self.keys[i]]
                # Prefer visible evidence to menu mentions of the identical term.
                available = (r for r in rows if r.media_id not in used)
                chosen = min(available, key=lambda r: (r.field != "visible dish", r.media_id), default=None)
                if chosen is None:
                    continue
                used.add(chosen.media_id)
                items.append({**chosen.summary(), "photos": len({r.media_id for r in rows}),
                              "cosine": round(float(np.clip(scores[i], -1, 1)), 4)})
                if len(items) == LIMIT:
                    break
        return {"items": items, "terms": len(self.keys), "indexed": self.indexed, "expected": self.expected}


def related(conn, phrase):
    query = QueryEncoder().get(conn, phrase)
    conn.execute("SAVEPOINT related")
    try:
        catalog = Catalog(conn, query.key)
    finally:
        conn.execute("RELEASE related")
    return catalog.rank(query)
