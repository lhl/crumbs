"""Place-name matching for text read from photos (AUDIT BUG-13).

A name read from a sign, menu, or receipt is compared with a place's names
(OSM `name` plus its alternates: `name:*`, `alt_name`, `official_name`,
`short_name`, `brand`). Before comparing, both sides are normalized:

- Unicode NFKC (full-width Latin and half-width kana fold to one form),
  casefold, punctuation to spaces;
- generic words dropped ("cafe", "restaurant", "bar", 店, 食堂, ...), since
  they say what a place is, not which one.

What remains (the core) must be specific: at least 4 Latin letters/digits,
or 2 CJK characters. A short or generic name ("cafe", "bar", one kanji)
matches nothing, which is what used to let it match every place that
contained it. Scores:

- 1.0   cores equal (spaces ignored)
- 0.9   one core contains the other and covers at least 60% of it
- 0.85  one contains the other as whole words ("Shake Shack: Roppongi" /
        "Shake Shack", "OUCA" / "Japanese Ice Ouca"), or, for CJK, covering
        at least 30% (老山東 / 老山東牛肉家常麵店). Latin containment always
        needs whole words: "POLA" in "Amapola", "JAPAN" in "Japanese" and
        "APPY'S" in "Snappy's" do not count,
        nor a name that is short once its generic words are gone
        ("Bistro Ebisu" -> "ebisu", 麻布食堂 -> 麻布: district names)
- else difflib's ratio, only when both cores are long enough for a ratio
  to mean something (6+ Latin, 3+ CJK characters)
Accept at MATCH_MIN. Calibrated on the 16,570 local extractions with GPS
(2026-11-07): see the worklog entry for what changed against v1.

Script variants are measured separately in venue_names (FEAT-PLC-02).
They do not automatically change these production sign-match scores.
"""

import json
import re
import unicodedata
from difflib import SequenceMatcher

MATCH_MIN = 0.8
_GENERIC_WORDS = {
    "the", "and", "restaurant", "restaurants", "cafe", "café", "coffee", "bar", "bistro", "kitchen",
    "dining", "diner", "eatery", "shop", "store", "house", "grill", "food", "foods", "co", "ltd",
    "inc", "main", "branch", "station", "est", "since",
    "trattoria", "pizzeria", "osteria", "taqueria", "brasserie", "izakaya", "cafeteria",
}
_GENERIC_CJK = sorted(["本店", "支店", "分店", "総本店", "店", "食堂", "レストラン", "カフェ", "餐廳", "餐厅",
                       "咖啡", "喫茶", "酒場", "居酒屋", "株式会社", "有限会社"], key=len, reverse=True)
_GENERIC_CJK_SET = set(_GENERIC_CJK)
COMMON_VENUE_TERMS = {"sushi", "soba", "ramen", "udon", "coffee", "sushiya", "すし", "スシ", "寿司", "鮨",
           "焼肉", "ラーメン", "らーめん", "そば", "うどん", "コーヒー", "食堂", "酒場", "居酒屋",
           "本店", "支店", "分店", "総本店", "レストラン", "カフェ", "餐廳", "餐厅", "咖啡", "喫茶",
           "株式会社", "有限会社"}
_PUNCT = re.compile(r"[^\w\s]|_", re.UNICODE)


def is_cjk(ch: str) -> bool:
    o = ord(ch)
    return (0x3040 <= o <= 0x30FF or 0x3400 <= o <= 0x4DBF or 0x4E00 <= o <= 0x9FFF
            or 0xAC00 <= o <= 0xD7AF or 0xF900 <= o <= 0xFAFF)


def folded(value: str) -> str:
    """Match width and case while retaining punctuation and word boundaries."""
    return unicodedata.normalize("NFKC", value).casefold()


def normalize(name: str) -> str:
    t = folded(name or "")
    return " ".join(_PUNCT.sub(" ", t).split())


def core_words(name: str) -> list[str]:
    """Normalized words without generic words or generic CJK affixes."""
    words = normalize(name).split()
    out = []
    for w in words:
        if w in _GENERIC_WORDS or (w in _GENERIC_CJK_SET and len(words) > 1):
            continue
        for g in _GENERIC_CJK:
            if w != g:  # an affix goes; a name that is only the generic word stays
                w = w.replace(g, "")
        if w:
            out.append(w)
    return out


def core(name: str) -> str:
    """Normalized name without generic words; spaces removed."""
    return "".join(core_words(name))


def specific(c: str) -> bool:
    cjk = sum(1 for ch in c if is_cjk(ch))
    return cjk >= 2 or (len(c) - cjk) >= 4


def distinctive(c: str) -> bool:
    """Additional guard against generic or number-only venue aliases."""
    return specific(c) and any(ch.isalpha() for ch in c) and c not in COMMON_VENUE_TERMS


def _long_enough(c: str) -> bool:
    cjk = sum(1 for ch in c if is_cjk(ch))
    return cjk >= 3 or (len(c) - cjk) >= 6


def _contains_words(short: list[str], long_: list[str]) -> bool:
    n = len(short)
    return any(long_[i:i + n] == short for i in range(len(long_) - n + 1))


def matched_words(a: str, b: str) -> list[str] | None:
    """The words a match rests on, unless the two names are the same once
    normalized: the shorter core's words. Callers check these are not a
    locality name (signage.py), e.g. "ROPPONGI" vs "Hub Roppongi", or
    "EBISU" vs "Bistro Ebisu" (equal cores once "bistro" goes)."""
    if normalize(a) == normalize(b):
        return None
    wa, wb = core_words(a), core_words(b)
    return min(wa, wb, key=lambda w: len("".join(w)))


def similarity(a: str, b: str) -> float:
    wa, wb = core_words(a), core_words(b)
    ca, cb = "".join(wa), "".join(wb)
    if not (specific(ca) and specific(cb)):
        return 0.0
    if ca == cb:
        return 1.0
    (short, sw, sname), (long_, lw, _) = sorted(((ca, wa, a), (cb, wb, b)), key=lambda x: len(x[0]))
    if short in long_:
        latin_ok = any(is_cjk(ch) for ch in short) or _contains_words(sw, lw)
        if len(short) / len(long_) >= 0.6 and latin_ok:
            return 0.9
        # "Bistro Ebisu" is "ebisu" once generic words go: a district, which
        # many signs mention. A contained name must be whole, or long enough.
        stripped = len(short) < len(normalize(sname).replace(" ", ""))
        if stripped and not _long_enough(short):
            return 0.0
        if any(is_cjk(ch) for ch in short):
            if len(short) / len(long_) >= 0.3:
                return 0.85
        elif _contains_words(sw, lw):  # Latin: whole words only ("JAPAN" is not in "Japanese")
            return 0.85
        # otherwise only the length-gated ratio below can match (plurals, typos)
    if not (_long_enough(ca) and _long_enough(cb)):
        return 0.0
    return SequenceMatcher(None, ca, cb).ratio()


def best_name(read: str, names: list[str]) -> tuple[float, str | None]:
    best, which = 0.0, None
    for n in names:
        s = similarity(read, n)
        if s > best:
            best, which = s, n
    return best, which


ALT_TAGS = ("alt_name", "official_name", "short_name", "brand", "old_name", "loc_name")


def alternate_names(tags: dict) -> list[str]:
    """Alternate names from OSM tags, primary `name` excluded, deduplicated."""
    out = []
    for k, v in tags.items():
        if k.startswith("name:") or k in ALT_TAGS:
            for part in str(v).split(";"):
                part = part.strip()
                if part and part != tags.get("name") and part not in out:
                    out.append(part)
    return out


def place_names(row) -> list[str]:
    names = [row["name"]]
    try:
        names += json.loads(row["names_json"] or "[]")
    except (KeyError, IndexError, ValueError, TypeError):
        pass
    return names


def photo_names(conn, visit_id) -> set[str]:
    """Distinct place readings from the active extractions at one stop."""
    return {item["name"] for (data,) in conn.execute(
        """SELECT e.data_json FROM visit_media vm JOIN current_extraction e
           ON e.media_id=vm.media_id WHERE vm.visit_id=?""", (visit_id,))
        for item in json.loads(data).get("place_name_candidates", []) if item.get("name")}
