"""Helpers for classifying reservation calls without changing their category."""

import re


RESERVATION_ACTION_ALIASES = {
    "new": "new",
    "create": "new",
    "book": "new",
    "booking": "new",
    "update": "update",
    "change": "update",
    "modify": "update",
    "cancel": "cancel",
    "cancellation": "cancel",
    "canceled": "cancel",
    "cancelled": "cancel",
    "question": "question",
    "questions": "question",
    "other": "other",
}


def _normalize_action(value):
    if isinstance(value, dict):
        value = value.get("value") or value.get("name") or value.get("label")
    if not isinstance(value, str):
        return None

    normalized = value.strip().lower().replace("-", "_")
    if normalized in RESERVATION_ACTION_ALIASES:
        return RESERVATION_ACTION_ALIASES[normalized]
    if "cancel" in normalized:
        return "cancel"
    return None


def classify_reservation_action(
    *,
    category,
    variables=None,
    summary="",
    disposition=None,
):
    """Return the caller's reservation action, or ``None`` when unknown.

    Structured values take precedence. The summary/request fallback handles
    unhandled calls, which do not have a host disposition yet.
    """
    if category != "reservation":
        return None

    if disposition == "reservation_canceled":
        return "cancel"

    variables = variables if isinstance(variables, dict) else {}
    for key in (
        "reservation_action",
        "reservation_intent",
        "reservation_request_type",
        "request_type",
    ):
        action = _normalize_action(variables.get(key))
        if action:
            return action

    request_values = [
        variables.get("request"),
        variables.get("reservation_request"),
        variables.get("user_message"),
        summary,
    ]
    request_text = " ".join(
        value.strip() for value in request_values if isinstance(value, str) and value.strip()
    )
    if re.search(r"\bcancel\w*\b", request_text, flags=re.IGNORECASE):
        return "cancel"

    return None
