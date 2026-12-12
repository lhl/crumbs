"""Adapt Shisa DE's typed image decisions to Crumbs photo triage."""

import time

from . import model_endpoints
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


def classify_photo(decision, path, target):
    image = model_image(path, target)
    try:
        result = decision.classify({}, HEADS, image=image, calibrated=False)
    except Exception as e:
        # SDK exceptions may embed the response body; don't print uploaded content.
        raise model_endpoints.ModelRequestError(e) from None
    category, evidence = result["category"], result["evidence_types"]
    if category not in CATEGORIES or not isinstance(evidence, list) or any(
        item not in EVIDENCE_ENUM for item in evidence
    ):
        raise ValueError("invalid decision model output")
    # Image probabilities are not calibrated; don't present them as high confidence.
    labels = {"category": category, "evidence_types": evidence, "confidence": "low"}
    return {"parsed": labels, "raw": {}, "content": ""}
