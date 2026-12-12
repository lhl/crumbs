"""Exercise the active profile with only generated text cards and a memory database."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import time

from . import agent, classify, db, extract, model_endpoints, names
from .images import MAGICK


CASES = {
    "menu": ("VIOLET HARBOR CAFE\nDINNER MENU\nCedar soup    7\nLemon tea    2", "Cedar soup"),
    "receipt": ("GOLDEN KITE DINER\nRECEIPT\nRice bowl   12.00\nTOTAL  12.00\nPAID", "Rice bowl"),
    "sign": ("NORTH WIND INN\nHOTEL RECEPTION", None),
    "blank": ("", None),
}


def _draw(path, text):
    args = [MAGICK, "-size", "960x540", "xc:white"]
    if text:
        args += ["-font", "DejaVu-Sans", "-pointsize", "60", "-fill", "#182f2d",
                 "-gravity", "center", "-annotate", "0", text]
    subprocess.run([*args, "-strip", str(path)], check=True, capture_output=True, timeout=20)


def _read(case, path):
    text, dish = CASES[case]
    t = time.monotonic()
    decision = classify.classify_one(path)["parsed"]
    routed = decision["category"] == "food" or bool(set(decision["evidence_types"]) & extract.EVIDENCE_EVIDENCE)
    elapsed = time.monotonic()
    data = extract.extract_one(path)["parsed"]  # exercise even an abstention
    checks = {"routing": routed == bool(text)}
    if not text:
        checks["abstention"] = (data["cannot_determine"] and not data["dish_candidates"]
                                and not data["place_name_candidates"] and not data["visible_text"].strip())
    else:
        title = names.normalize(text.splitlines()[0])
        checks["text"] = title in names.normalize(data["visible_text"])
        checks["place_text"] = any(names.normalize(p["name"]) == title for p in data["place_name_candidates"])
        if dish:
            checks["dish_basis"] = any(names.normalize(d["name"]) == names.normalize(dish)
                                       and d["basis"] == "read_on_" + case for d in data["dish_candidates"])
    return {"category": decision["category"], "evidence": decision["evidence_types"], "checks": checks,
            "decision_s": round(elapsed - t, 2), "vision_s": round(time.monotonic() - elapsed, 2)}


def _ask(conn, menu):
    """Exercise tool planning against a known record independent of vision quality."""
    conn.row_factory = sqlite3.Row
    db.init_schema(conn)
    conn.executescript("""
        INSERT INTO source_imports(kind,scope,source_ref) VALUES ('photos','synthetic','synthetic');
        INSERT INTO media_items(content_hash,source_path,rel_path,captured_local,import_id)
            VALUES ('synthetic','generated','menu.jpg','2025-04-17 12:00:00',1);
        INSERT INTO visits(started_at,ended_at,photo_count,created_by)
            VALUES ('2025-04-17 12:00:00','2025-04-17 12:00:00',1,'synthetic');
        INSERT INTO visit_media VALUES (1,1);
    """)
    record = {"visible_text": CASES["menu"][0], "dish_candidates": [{"name": "Cedar soup", "basis": "read_on_menu"}],
              "place_name_candidates": [], "cannot_determine": False}
    conn.execute("INSERT INTO extractions(media_id,model,checkpoint,data_json) VALUES (1,?,'synthetic',?)",
                 (model_endpoints.production_models()[1], json.dumps(record)))

    def run(question):
        result = agent.run_agent(conn, question, vision=lambda c, mid, q: agent._read_image(menu, q))
        info = result["agent"]
        tools = [s["tool"] for s in info["trace"] if s["step"] == "tool"]
        used = bool(info["used"] and tools and not info.get("error"))
        return result, tools, used

    hit, tools, ok = run("On what date did I see cedar soup on a menu? Use YYYY-MM-DD and cite the visit.")
    miss, empty_tools, empty_ok = run("Have I been to the fictional Mint Zeppelin Observatory?")
    grounded = hit["agent"].get("grounding", {})
    return {"tools": tools, "empty_tools": empty_tools, "checks": {
        "cited_date": ok and "2025-04-17" in hit["answer"] and 1 in hit["evidence"]["visits"]
        and (1 in grounded.get("cited", []) or 1 in grounded.get("cited_photos", [])),
        "empty_lookup": empty_ok and miss["status"] == "unknown" and not miss["results"],
    }}


def _replicas(servers, menu):
    """Check one synthetic image per additional batch endpoint."""
    checks = {}
    for role, targets in servers.items():
        for number, target in enumerate(targets[1:], 2):
            if role == "decision":
                decision = classify.classify_one(menu, target=target)["parsed"]
                ok = decision["category"] == "food" or "menu" in decision["evidence_types"]
            else:
                reading = extract.extract_one(menu, target=target)["parsed"]
                title = CASES["menu"][0].splitlines()[0]
                ok = names.normalize(title) in names.normalize(reading["visible_text"])
            checks[f"{role}_server_{number}"] = ok
    return checks


def check():
    servers = {role: model_endpoints.batch_targets(role) for role in ("decision", "vision")}
    for targets in servers.values():
        for target in targets:
            target.key()
    models = {r: model_endpoints.endpoint(r).storage_model for r in ("decision", "vision", "general")}
    with tempfile.TemporaryDirectory() as tmp:
        cases = {}
        for key, (text, _) in CASES.items():
            path = Path(tmp) / f"{key}.jpg"
            _draw(path, text)
            cases[key] = _read(key, path)
        replicas = _replicas(servers, Path(tmp) / "menu.jpg")
        with closing(sqlite3.connect(":memory:")) as conn:
            ask = _ask(conn, Path(tmp) / "menu.jpg")
    checks = [value for part in (*cases.values(), ask) for value in part["checks"].values()]
    checks.extend(replicas.values())
    return {"models": models, "replicas": replicas, "cases": cases, "ask": ask, "passed": sum(checks), "total": len(checks),
            "ready": all(checks)}
