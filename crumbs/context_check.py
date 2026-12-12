"""Measure Ask prompt sizes and prefill on local llama.cpp without opening an archive."""

from contextlib import contextmanager
from dataclasses import replace
import json
import math
import time

from . import agent, model_endpoints


@contextmanager
def _checking(stage):
    try:
        yield
    except Exception as error:
        # Server errors may include paths, request data or a private URL.
        reason, _ = model_endpoints.failure(error)
        raise ValueError(f"Context check failed at {stage} ({reason}). Check llama.cpp token counting "
                         "and support for tool calls in the chat template.") from None


def _moment(index):
    photo = 10000 + 5 * index
    clock = f"{6 + index % 18:02d}"
    return {
        "photo_id": photo, "start": clock + ":02", "end": clock + ":14",
        "names": [f"Paper Kite Kitchen {index}"], "texts": ["季節のおすすめ"],
        "media": [photo, photo + 1, photo + 2], "food": [photo],
        "text_photos": [photo + 1, photo + 2],
        "dishes": [{"name": "Cedar soup", "basis": "read_on_menu"}, {"name": "Lemon tea", "basis": "seen"}],
    }


def _exchange(tool, requests):
    calls, results = [], []
    for index, (args, result) in enumerate(requests):
        identifier = f"{tool}_{index}"
        calls.append({"type": "function", "id": identifier, "function": {"name": tool, "arguments": json.dumps(args)}})
        results.append({"role": "tool", "name": tool, "tool_call_id": identifier,
                        "content": json.dumps(result, ensure_ascii=False)})
    return [{"role": "assistant", "content": "", "tool_calls": calls}, *results]


def _prompt(target, days, per_day):
    """Exercise the real planner template and moment representation with invented results."""
    messages = [
        {"role": "system", "content": agent.SYSTEM},
        {"role": "user", "content": "Which day did I see Cedar soup on the menu near Paper Kite Garden?"},
    ]
    if days:
        dates = [f"2025-04-{i + 10:02d}" for i in range(days)]
        hits = [{"photo_id": 13000 + i, "visit_id": i + 50, "date": day, "time": "10:20",
                 "photo_text": ["Paper Kite Garden"]} for i, day in enumerate(dates)]
        messages.extend(_exchange("find_photos", [({"text": "Paper Kite Garden"},
                                                   {"photos": hits, "total_found": len(hits)})]))
        lookups = []
        for i, day in enumerate(dates):
            lines = [_moment(i * per_day + j) for j in range(per_day)]
            lookups.append(({"date": day}, agent.timeline_result(day, lines)))
        messages.extend(_exchange("day_timeline", lookups))
    return agent.chat_body(target, messages, agent.tool_specs(has_location=True, owner=True))


def _positive(value):
    if type(value) is not int or value <= 0:
        raise ValueError("Expected a positive token count")
    return value


def _measure(target, context, name, days, per_day):
    body = _prompt(target, days, per_day)
    with _checking(f"{name} token count"):
        counted = model_endpoints._json_request(target, "/chat/completions/input_tokens", 30, body)
        size = _positive(counted["input_tokens"])
    result = {"days": days, "moments": days * per_day, "input_tokens": size,
              "remaining_tokens": max(0, context - size), "fits_with_answer": size + agent.MAX_TOKENS <= context}
    if size >= context:
        return result
    # No answer is evaluated. Force the server to process the entire prompt
    # and stop after one generated token. Never print the completion.
    with _checking(f"{name} prefill"):
        start = time.monotonic()
        response = model_endpoints.chat(target, {**body, "max_tokens": 1, "cache_prompt": False}, timeout=600)
        result["request_s"] = round(time.monotonic() - start, 3)
        result["used_tokens"] = _positive(response["usage"]["prompt_tokens"])
        if result["used_tokens"] != size:
            # A truncated prompt or a different template invalidates this estimate.
            result["fits_with_answer"] = None
        timings = response.get("timings") or {}
        if timings.get("prompt_n") and timings.get("prompt_ms"):
            elapsed = float(timings["prompt_ms"])
            if not math.isfinite(elapsed) or elapsed < 0:
                raise ValueError("Invalid prompt time")
            result["prefill_tokens"] = _positive(timings["prompt_n"])
            result["prefill_ms"] = round(elapsed, 1)
    return result


def check():
    target = model_endpoints.endpoint("general")
    if target.provider != "glimmer" or not target.local or target.model:
        raise ValueError("Use a local llama.cpp server with GLIMMER_URL on loopback. Leave GLIMMER_MODEL unset.")
    server = replace(target, base_url=target.base_url.removesuffix("/v1"))
    with _checking("server settings"):
        props = model_endpoints._json_request(server, "/props", 10)
        context = _positive(props["default_generation_settings"]["n_ctx"])
    return {"context_tokens": context, "answer_tokens": agent.MAX_TOKENS,
            "cases": {name: _measure(target, context, name, days, count) for name, days, count in (
                ("question", 0, 0), ("six_moments", 1, 6), ("full_day", 1, agent.MAX_MOMENTS),
                ("four_days", 4, agent.MAX_MOMENTS))}}
