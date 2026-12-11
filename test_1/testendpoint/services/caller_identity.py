"""Resolve a live caller's display name without exposing GHL credentials."""

import json
import logging
from datetime import timedelta

from django.utils import timezone

from owner_agent.services.ghl_client import GHLAPIError, lookup_contact_by_phone
from testendpoint.utils.phone import _normalize_phone_number


logger = logging.getLogger(__name__)
LOOKUP_RETRY_AFTER = timedelta(minutes=10)


def clean_caller_name(value) -> str:
    if isinstance(value, dict):
        value = " ".join(
            str(part).strip()
            for part in (value.get("first_name"), value.get("last_name"))
            if part
        )
    if not isinstance(value, str):
        return ""
    name = " ".join(value.split()).strip()
    if not name or name.lower() in {"unknown", "n/a", "none", "null"}:
        return ""
    return name[:255]


def extracted_retell_name(call: dict) -> str:
    """Read a name already extracted by Retell's variables/analysis."""
    sources = [
        call.get("retell_llm_dynamic_variables"),
        call.get("collected_dynamic_variables"),
        call.get("metadata"),
        (call.get("call_analysis") or {}).get("custom_analysis_data"),
    ]
    for source in sources:
        if not isinstance(source, dict):
            continue
        for key in ("user_name", "caller_name", "name"):
            name = clean_caller_name(source.get(key))
            if name:
                return name
    return ""


def _contact_name(contact: dict) -> str:
    if not isinstance(contact, dict):
        return ""
    name = clean_caller_name(contact.get("name") or contact.get("contactName"))
    if name:
        return name
    return clean_caller_name({
        "first_name": contact.get("firstName") or contact.get("first_name"),
        "last_name": contact.get("lastName") or contact.get("last_name"),
    })


def lookup_caller_name(phone_number, phone: str, *, fallback_name: str = ""):
    """Return ``(name, source)`` using GHL first and Retell second."""
    fallback_name = clean_caller_name(fallback_name)
    location = getattr(phone_number, "location", None)
    ghl_location_id = str(getattr(location, "ghl_location_id", "") or "")
    token_env_var = str(getattr(location, "ghl_api_token_env_var", "") or "")
    normalized_phone = _normalize_phone_number(phone) or phone or ""

    if ghl_location_id and normalized_phone:
        try:
            contacts = lookup_contact_by_phone(
                ghl_location_id=ghl_location_id,
                phone=normalized_phone,
                token_env_var=token_env_var,
            )
            if len(contacts) == 1:
                name = _contact_name(contacts[0])
                if name:
                    return name, "ghl_contact"
        except GHLAPIError as exc:
            logger.info("GHL caller lookup unavailable for location %s: %s", ghl_location_id, exc)

    return fallback_name, "retell_tool" if fallback_name else ""


def enrich_call_session_name(session, phone_number, *, fallback_name: str = ""):
    """Cache GHL-first identity on a live CallSession."""
    fallback_name = clean_caller_name(fallback_name)
    now = timezone.now()
    attempted_at = session.caller_name_lookup_attempted_at
    lookup_is_fresh = attempted_at and now - attempted_at < LOOKUP_RETRY_AFTER

    # A GHL match is authoritative. A later Retell extraction must not replace
    # it. If GHL was already checked recently, keep the cached result.
    if session.caller_name_source == "ghl_contact":
        return session
    if lookup_is_fresh:
        if fallback_name and not session.caller_name:
            session.caller_name = fallback_name
            session.caller_name_source = "retell_tool"
            session.save(update_fields=["caller_name", "caller_name_source", "updated_at"])
        return session

    name, source = lookup_caller_name(
        phone_number,
        session.from_number or "",
        fallback_name=fallback_name,
    )
    session.caller_name = name
    session.caller_name_source = source
    session.caller_name_lookup_attempted_at = now
    session.save(update_fields=[
        "caller_name",
        "caller_name_source",
        "caller_name_lookup_attempted_at",
        "updated_at",
    ])
    return session


def extract_tool_name_from_retell_event(event) -> str:
    """Extract only explicit user_name/caller_name fields from a tool event."""
    raw = event if isinstance(event, list) else [event]
    for item in raw:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or item.get("type") or "").lower()
        if role in {"agent", "assistant", "user", "caller"}:
            continue
        candidates = [
            item.get("arguments"), item.get("args"), item.get("input"),
            item.get("parameters"), item.get("content"), item,
        ]
        for candidate in candidates:
            if isinstance(candidate, str):
                try:
                    candidate = json.loads(candidate)
                except (TypeError, ValueError):
                    continue
            if not isinstance(candidate, dict):
                continue
            for key in ("user_name", "caller_name"):
                name = clean_caller_name(candidate.get(key))
                if name:
                    return name
    return ""
