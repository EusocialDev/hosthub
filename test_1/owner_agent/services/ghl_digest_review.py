"""Review GHL communication before classifying private-event digest items."""

from datetime import datetime, timedelta, timezone as datetime_timezone
from typing import Any

from django.conf import settings

from testendpoint.utils.phone import _normalize_phone_number

from .ghl_client import GHLAPIError, get_contact_communication


COMMUNICATION_IN_PROGRESS = "communication_in_progress"
NO_COMMUNICATION = "no_communication"
AUTOMATIC_ONLY = "automatic_only"
NO_CONTACT = "no_contact"
UNAVAILABLE = "unavailable"


def _clean(value: Any) -> str:
    return " ".join(str(value or "").split())


def _message_date(message: dict[str, Any]) -> datetime | None:
    value = message.get("date_added")
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=datetime_timezone.utc)
    return parsed


def _automatic_markers() -> tuple[str, ...]:
    configured = getattr(
        settings,
        "GHL_PRIVATE_EVENT_AUTOMATED_MESSAGE_MARKERS",
        "",
    )
    if isinstance(configured, (list, tuple)):
        values = configured
    else:
        values = str(configured or "").split(",")
    return tuple(_clean(value).lower() for value in values if _clean(value))


def _is_automatic_message(message: dict[str, Any]) -> bool:
    body = _clean(message.get("body")).lower()
    if any(marker in body for marker in _automatic_markers()):
        return True

    source = _clean(message.get("source")).lower()
    if any(term in source for term in ("workflow", "automation", "trigger", "system")):
        return True

    # Automated messages sent through an integration generally have no GHL
    # user attached. A human outbound message normally carries user metadata.
    direction = _clean(message.get("direction")).lower()
    user_id = _clean(message.get("user_id"))
    user_name = _clean(message.get("user_name"))
    return direction == "outbound" and not user_id and not user_name


def _is_human_staff_message(message: dict[str, Any]) -> bool:
    if _is_automatic_message(message):
        return False

    direction = _clean(message.get("direction")).lower()
    if direction != "outbound":
        return False

    message_type = _clean(message.get("message_type")).lower()
    user_id = _clean(message.get("user_id"))
    user_name = _clean(message.get("user_name"))
    # A staff-sent SMS or email is the evidence needed for the digest. The
    # message type check is intentionally broad because GHL uses TYPE_EMAIL,
    # TYPE_SMS, and account-specific variants.
    return bool(user_id or user_name or "email" in message_type or "sms" in message_type)


def _message_excerpt(message: dict[str, Any], max_length: int = 220) -> str:
    body = _clean(message.get("body"))
    if len(body) <= max_length:
        return body
    return body[: max_length - 1].rstrip() + "…"


def _human_message_summary(message: dict[str, Any]) -> str:
    sender = _clean(message.get("user_name")) or "a team member"
    channel = _clean(message.get("message_type")).replace("TYPE_", "").lower()
    channel = channel or "message"
    sent_at = _message_date(message)
    date_text = sent_at.strftime("%b %-d") if sent_at else "recently"
    excerpt = _message_excerpt(message)
    if excerpt:
        return f"{sender} sent a {channel} on {date_text}: {excerpt}"
    return f"{sender} sent a {channel} on {date_text}."


def review_private_event_communication(
    call: Any,
    *,
    message_limit: int = 20,
) -> dict[str, Any]:
    """Review recent GHL communication for one unhandled private-event call.

    This function never changes HostHub state. It returns evidence for the
    digest classifier; failures remain visible so the call can safely stay in
    the owner-attention section.
    """
    location = getattr(call, "location", None)
    location_id = str(getattr(location, "ghl_location_id", "") or "")
    token_env_var = str(getattr(location, "ghl_api_token_env_var", "") or "")
    phone = _normalize_phone_number(getattr(call, "from_number", "")) or ""

    if not location_id or not phone:
        return {
            "status": UNAVAILABLE,
            "summary": "GHL communication could not be checked for this call.",
            "messages_considered": 0,
        }

    try:
        communication = get_contact_communication(
            ghl_location_id=location_id,
            phone=phone,
            token_env_var=token_env_var,
            limit=message_limit,
        )
    except GHLAPIError:
        return {
            "status": UNAVAILABLE,
            "summary": "GHL communication could not be checked for this call.",
            "messages_considered": 0,
        }

    if communication.get("contact_candidates"):
        return {
            "status": UNAVAILABLE,
            "summary": "GHL returned multiple possible contacts, so communication was not classified.",
            "messages_considered": 0,
        }
    if not communication.get("contact"):
        return {
            "status": NO_CONTACT,
            "summary": "No matching GHL contact was found.",
            "messages_considered": 0,
        }

    messages = [
        message
        for message in communication.get("messages", [])
        if isinstance(message, dict)
    ]
    messages.sort(key=lambda message: _message_date(message) or datetime.min.replace(tzinfo=datetime_timezone.utc))

    call_created_at = getattr(call, "created_at", None)
    if call_created_at is not None:
        if call_created_at.tzinfo is None:
            call_created_at = call_created_at.replace(tzinfo=datetime_timezone.utc)
        else:
            call_created_at = call_created_at.astimezone(datetime_timezone.utc)
        recent_cutoff = call_created_at - timedelta(days=7)
        messages = [
            message
            for message in messages
            if not _message_date(message) or _message_date(message) >= recent_cutoff
        ]

    human_messages = [
        message for message in messages if _is_human_staff_message(message)
    ]
    automatic_count = sum(1 for message in messages if _is_automatic_message(message))

    if human_messages:
        latest_human = human_messages[-1]
        return {
            "status": COMMUNICATION_IN_PROGRESS,
            "summary": (
                "Communication is already in progress in GHL; the HostHub call "
                f"remains unhandled. {_human_message_summary(latest_human)}"
            ),
            "messages_considered": len(messages),
            "human_message_count": len(human_messages),
            "automatic_message_count": automatic_count,
            "evidence_message_id": latest_human.get("id") or "",
            "latest_human_message": {
                "id": latest_human.get("id") or "",
                "message_type": latest_human.get("message_type") or "",
                "date_added": latest_human.get("date_added") or "",
                "user_name": latest_human.get("user_name") or "",
                "body": _message_excerpt(latest_human),
            },
        }

    return {
        "status": AUTOMATIC_ONLY if automatic_count else NO_COMMUNICATION,
        "summary": (
            "Only the standard automated GHL communication was found."
            if automatic_count
            else "No human GHL communication was found."
        ),
        "messages_considered": len(messages),
        "human_message_count": 0,
        "automatic_message_count": automatic_count,
    }


def review_private_event_calls(preview: Any) -> dict[int, dict[str, Any]]:
    """Review only unhandled private-event calls represented by a preview."""
    from testendpoint.models import Call

    call_ids = [
        item["call_id"]
        for item in preview.call_assessments
        if item.get("status") != "handled"
        and item.get("display_category") in {"private_events", "private_event"}
    ]
    if not call_ids:
        return {}

    calls = Call.objects.filter(id__in=call_ids).select_related("location")
    return {
        call.id: review_private_event_communication(call)
        for call in calls
    }
