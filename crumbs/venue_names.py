"""Offline name comparisons. Aliases are search hints, never identity or presence."""
from collections import Counter
from dataclasses import dataclass
import json
import re
import subprocess
import unicodedata

from . import checkins, names
from .geo import haversine_m

RULES = ("strict", "compact", "core", "tokens", "script", "romaji")
_KANA = re.compile("[ぁ-ゖァ-ヺー]")
_COMMON = {"sushi", "soba", "ramen", "udon", "coffee", "sushiya", "すし", "スシ", "寿司", "鮨",
           "焼肉", "ラーメン", "らーめん", "そば", "うどん", "コーヒー", "食堂", "酒場", "居酒屋",
           "本店", "支店", "分店", "総本店", "レストラン", "カフェ", "餐廳", "餐厅", "咖啡", "喫茶",
           "株式会社", "有限会社"}


def _transform(values: set[str], rules: str) -> dict[str, str]:
    if not values:
        return {}
    ordered = sorted(values)
    # Send a batch on stdin. No names in command arguments, files or logs.
    try:
        output = subprocess.run(["uconv", "-f", "utf-8", "-t", "utf-8", "-x", rules],
                                capture_output=True, input="\n".join(ordered).encode(), check=True, timeout=60)
        return dict(zip(ordered, output.stdout.decode().split("\n"), strict=True))
    except (OSError, ValueError, subprocess.SubprocessError):
        raise ValueError("Name comparison needs the ICU uconv tool and its transliteration data") from None


@dataclass(frozen=True, slots=True)
class Form:
    strict: str
    compact: str
    core: str
    tokens: tuple[str, ...]
    script: str
    romaji: str
    kana: bool


def _latin(value):
    if not value:
        return ""
    value = "".join(c for c in unicodedata.normalize("NFD", value.casefold()) if c not in ("\u0304", "\u0302"))
    return value if len(value) >= 5 and value.isascii() and value.isalpha() and value not in _COMMON else ""


def forms(values):
    """Build comparable forms in bulk. Do not guess readings of kanji."""
    words = {name: names.core_words(name) for name in set(values)}
    stems = {"".join(w) for w in words.values() if any(names.is_cjk(c) for part in w for c in part)}
    scripts = _transform(stems, "Traditional-Simplified; Hiragana-Katakana; NFC")
    kana = {key for key in stems if key and not _KANA.sub("", key)}
    latin = _transform(kana, "Hiragana-Katakana; Katakana-Latin; NFC")
    result = {}
    for name, parts in words.items():
        normalized = names.normalize(name)
        core = "".join(parts)
        if not names.specific(core) or not any(c.isalpha() for c in core) or core in _COMMON:
            result[name] = Form(normalized, "", "", (), "", "", False)
            continue
        result[name] = Form(normalized, normalized.replace(" ", ""), core,
                            tuple(sorted(parts)) if len(parts) > 1 else (),
                            scripts.get(core, core), _latin(latin.get(core, core)), core in kana)
    return result


def match(left, right):
    """Strongest matching rule for this pair, or None."""
    for key in RULES:
        value = getattr(left, key)
        if value and value == getattr(right, key) and (key != "romaji" or left.kana != right.kana):
            return key
    return None


def _references(conn):
    refs, _ = checkins.matches(conn)
    for vid, ref, places, result, food in checkins.evaluation_cases(conn, refs):
        candidates = {p["id"]: names.place_names(p) for p in places
                      if haversine_m(p["lat"], p["lon"], ref["lat"], ref["lon"]) <= checkins.IDENTITY_M}
        readings = set()
        for (data,) in conn.execute(
                """SELECT e.data_json FROM visit_media vm JOIN current_extraction e
                   ON e.media_id=vm.media_id WHERE vm.visit_id=?""", (vid,)):
            readings.update(r["name"] for r in json.loads(data).get("place_name_candidates", []) if r.get("name"))
        yield ref["venue_name"], candidates, result["top_place_id"] if result else None, readings, food


def evaluate(conn):
    """Count cumulative matches on the same stop references as evaluate-places."""
    examples = list(_references(conn))
    values = set()
    for venue, candidates, _, readings, _ in examples:
        values.add(venue)
        values.update(readings)
        for aliases in candidates.values():
            values.update(aliases)
    lookup = forms(values)
    metrics = {group: {rule: Counter(candidate=0, multiple=0, top1=0, photo_text=0) for rule in RULES} for group in ("all", "food")}
    samples = Counter()
    for venue, candidates, top, readings, food in examples:
        candidate_hits = {rule: set() for rule in RULES}
        for pid, aliases in candidates.items():
            for alias in aliases:
                if rule := match(lookup[venue], lookup[alias]):
                    candidate_hits[rule].add(pid)
        read_matches = {match(lookup[venue], lookup[value]) for value in readings}
        for group in (("all", "food") if food else ("all",)):
            samples[group] += 1
            hits, read = set(), False
            for rule in RULES:
                hits.update(candidate_hits[rule])
                read |= rule in read_matches
                metrics[group][rule].update(candidate=bool(hits), multiple=len(hits) > 1,
                                            top1=top in hits, photo_text=read)
    return {"identity_m": checkins.IDENTITY_M,
            **{group: {"references": samples[group], "cumulative": report} for group, report in metrics.items()}}
