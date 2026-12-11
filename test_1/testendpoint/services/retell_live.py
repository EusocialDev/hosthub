"""Retell live-call ingestion and HostHub access helpers."""

from django.db import transaction
from django.utils import timezone
from dateutil import parser as dateparser

from testendpoint.models import CallSession, PhoneNumber
from testendpoint.services.retell_adapter import _timestamp_to_datetime
from testendpoint.services.caller_identity import enrich_call_session_name, extracted_retell_name
from testendpoint.utils.phone import _normalize_phone_number


def _retell_call(payload: dict) -> dict:
    call = payload.get("call") if isinstance(payload, dict) else None
    return call if isinstance(call, dict) else (payload if isinstance(payload, dict) else {})


def _phone_for_retell_call(call: dict):
    metadata = call.get("metadata") or {}
    phone_id = metadata.get("hosthub_phone_number_id")
    if phone_id:
        phone = PhoneNumber.objects.filter(id=phone_id, is_active=True).select_related(
            "account", "location"
        ).first()
        if phone:
            return phone

    normalized_to = _normalize_phone_number(
        call.get("to_number") or call.get("to") or ""
    )
    if not normalized_to:
        return None

    for phone in PhoneNumber.objects.filter(is_active=True).select_related(
        "account", "location"
    ):
        if _normalize_phone_number(phone.number) == normalized_to:
            return phone
    return None


@transaction.atomic
def ingest_retell_live_event(payload: dict) -> CallSession | None:
    """Create/update a live session from Retell call_started/call_ended events.

    The session is only created when the destination phone is registered in
    HostHub. That keeps unknown provider calls out of the tenant-visible live
    call list and gives all later reads a reliable account/location boundary.
    """
    event = payload.get("event") if isinstance(payload, dict) else None
    call = _retell_call(payload)
    provider_call_id = call.get("call_id")
    if not provider_call_id:
        return None

    phone = _phone_for_retell_call(call)
    if not phone:
        return None

    now = timezone.now()
    started_at = _timestamp_to_datetime(call.get("start_timestamp")) or now
    ended_at = _timestamp_to_datetime(call.get("end_timestamp"))
    is_ended = event in {"call_ended", "call_analyzed"} or bool(ended_at)
    status = CallSession.Status.COMPLETED if is_ended else CallSession.Status.ACTIVE
    call_id = f"retell_{provider_call_id}"

    session, _ = CallSession.objects.select_for_update().get_or_create(
        call_id=call_id,
        defaults={
            "provider": CallSession.Provider.RETELL,
            "provider_call_id": provider_call_id,
            "status": status,
            "from_number": _normalize_phone_number(call.get("from_number") or call.get("from")),
            "to_number": _normalize_phone_number(call.get("to_number") or call.get("to"))
            or _normalize_phone_number(phone.number),
            "started_at": started_at,
            "ended_at": ended_at,
            "last_event_at": now,
        },
    )

    update_fields = ["provider", "provider_call_id", "last_event_at", "updated_at"]
    session.provider = CallSession.Provider.RETELL
    session.provider_call_id = provider_call_id
    session.last_event_at = now
    if call.get("from_number") or call.get("from"):
        session.from_number = _normalize_phone_number(call.get("from_number") or call.get("from"))
        update_fields.append("from_number")
    session.to_number = _normalize_phone_number(call.get("to_number") or call.get("to")) or session.to_number
    update_fields.append("to_number")
    if started_at and not session.started_at:
        session.started_at = started_at
        update_fields.append("started_at")
    if is_ended:
        session.status = status
        session.ended_at = ended_at or session.ended_at or now
        update_fields.extend(["status", "ended_at"])
    elif session.status != CallSession.Status.ACTIVE:
        session.status = CallSession.Status.ACTIVE
        update_fields.append("status")
    session.save(update_fields=list(dict.fromkeys(update_fields)))
    enrich_call_session_name(
        session,
        phone,
        fallback_name=extracted_retell_name(call),
    )
    return session
