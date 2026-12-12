"""Adapt Shisa DE's typed image decisions to Crumbs photo triage."""

import time

from . import model_endpoints, probabilities
from .images import model_image
from .classify import EVIDENCE_ENUM

CATEGORIES = {
    "sightseeing": "A landmark, viewpoint, or tourist scene",
    "trip": "Travel context such as transit, a hotel, or a street abroad",
    "personal": "People or everyday life at home",
    "food": "A dish, meal, menu, restaurant receipt, or other restaurant food context",
    "unknown": "None fits or there is insufficient visible evidence",
}
HEADS = {
    "category": {"labels": list(CATEGORIES), "prompt": "Which category best fits this photo? " +
                 "; ".join(f"{label} = {description}" for label, description in CATEGORIES.items())},
    "evidence_types": {"labels": EVIDENCE_ENUM, "multi_label": True,
                       "prompt": "Is there visible evidence of {label} in this photo?"},
}


def client(target):
    try:
        import httpx
        from shisa_de import DecisionModel
    except ImportError as e:
        raise ValueError("Install the decision backend with pip install -e '.[shisa]'") from e
    class DecisionTransport(httpx.HTTPTransport):
        """Retry just the failed request within a multi-read decision."""

        def handle_request(self, request):
            response = super().handle_request(request)
            delay = model_endpoints.retry_delay(response.status_code, response.headers)
            if delay is None:
                return response
            response.close()
            time.sleep(delay)
            return super().handle_request(request)

    # An explicit empty key disables the SDK's implicit SHISA_API_KEY lookup
    # for custom endpoints. Cap concurrent reads per photo; Crumbs also has workers.
    return DecisionModel(base_url=target.base_url, model=target.model, api_key=target.key() or "", max_workers=2,
                         transport=DecisionTransport(retries=1))


def _scores(result):
    """Keep only complete numeric scores already produced by this image decision."""
    out = {}
    answers = getattr(result, "answers", None)
    category = answers.get("category") if isinstance(answers, dict) else None
    if getattr(category, "score_semantics", None) == "option-softmax":
        dist = getattr(category, "probabilities", None)
        if isinstance(dist, dict) and dist.keys() == CATEGORIES.keys():
            out["category_probs"] = probabilities.distribution(dict(dist))
    # The SDK removes individual binary answers after constructing the list.
    # Its per-label metadata keeps the yes score even below the selection threshold.
    raw = getattr(result, "raw", None)
    if isinstance(raw, dict):
        values = {}
        for key in EVIDENCE_ENUM:
            item = raw.get(f"evidence_types:{key}")
            value = item.get("noul") if isinstance(item, dict) else None
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
                break
            values[key] = value
        else:
            out["evidence_probs"] = values
    return out


def classify_photo(decision, path, target):
    image = model_image(path, target)
    try:
        result = decision.classify({}, HEADS, image=image, calibrated=False)
    except Exception as e:
        # SDK exceptions may embed the response body; don't print uploaded content.
        raise model_endpoints.ModelRequestError(e) from None
    if not isinstance(result, dict):
        raise ValueError("invalid decision model output")
    category, evidence = result.get("category"), result.get("evidence_types")
    if not isinstance(category, str) or category not in CATEGORIES or not isinstance(evidence, list) or any(
        item not in EVIDENCE_ENUM for item in evidence
    ):
        raise ValueError("invalid decision model output")
    # Image probabilities are not calibrated; don't present them as high confidence.
    labels = {"category": category, "evidence_types": evidence, "confidence": "low", **_scores(result)}
    return {"parsed": labels, "raw": {}, "content": "", "created_by": "classify-shisa-de-v1"}
