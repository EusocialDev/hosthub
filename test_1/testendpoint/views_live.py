import hashlib
import json

from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST
from django.http import JsonResponse, HttpResponseNotAllowed
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.db import transaction
from asgiref.sync import async_to_sync
from testendpoint.utils.phone import _normalize_phone_number

from testendpoint.models import CallAlert, CallSession, TranscriptTurn, PhoneNumber
from testendpoint.sse import publish
from testendpoint.services.caller_identity import clean_caller_name

@require_GET
def live_alerts_poll(request):
    limit = int(request.GET.get("limit", 10))
    alerts = (
        CallAlert.objects.filter(resolved_at__isnull=True).select_related("call").order_by("-created_at")[:limit]
    )

    data = [{
        "id": a.id,
        "call_id": a.call.call_id,
        "severity": a.severity,
        "reason_code":a.reason_code,
        "message":a.message,
        "from_number": a.call.from_number,
        "created_at": a.created_at.isoformat() if a.created_at else None,
    } for a in alerts]

    return JsonResponse({"server_time": timezone.now().isoformat(), "alerts": data})

@require_POST
def resolve_alert(request, alert_id: int):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    updated = CallAlert.objects.filter(id=alert_id, resolved_at__isnull=True).update(
        resolved_at=timezone.now()
    )

    return JsonResponse({"ok": True, "updated":bool(updated)})

#######   Live Transcript Endpoints   ########

@require_GET
@login_required
def get_transcript_turns(request, call_id:str):
    limit = int(request.GET.get("limit", 200))

    
    access = getattr(request.user, "hosthub_access", None)

    if not access or not access.is_active:
        raise Http404("call not found or access denied")
    allowed_location_ids = access.locations.filter(
        is_active=True,
    ).values_list("id", flat=True)

    allowed_numbers = {
        _normalize_phone_number(number)
        for number in PhoneNumber.objects.filter(
            account=access.account,
            location_id__in=allowed_location_ids,
            is_active=True,
        ).values_list("number", flat=True)
    }

    call_session = CallSession.objects.filter(call_id=call_id).first()
    if not call_session:
        raise Http404("call not found")
    
    normalized_to = _normalize_phone_number(call_session.to_number)
    if not normalized_to or normalized_to not in allowed_numbers:
        raise Http404("call not found or access denied")
    
    
    qs = (TranscriptTurn.objects
          .filter(call=call_session)
          .order_by("sequence", "id")[:limit]
          )

    turns = []
    for turn in qs:
        if call_session.provider == CallSession.Provider.RETELL and _is_structured_retell_event(turn.text):
            continue
        turns.append({
            "sequence": turn.sequence,
            "role": turn.role,
            "text": turn.text,
            "created_at": turn.created_at.isoformat() if turn.created_at else None,
        })

    return JsonResponse({"ok":True, "call_id":call_id, "turns": turns})


def _authorized_live_session(user, call_id):
    access = getattr(user, "hosthub_access", None)
    if not access or not access.is_active:
        raise Http404("call not found or access denied")

    allowed_location_ids = access.locations.filter(
        is_active=True,
    ).values_list("id", flat=True)
    allowed_numbers = {
        _normalize_phone_number(number)
        for number in PhoneNumber.objects.filter(
            account=access.account,
            location_id__in=allowed_location_ids,
            is_active=True,
        ).values_list("number", flat=True)
    }

    session = CallSession.objects.filter(call_id=call_id).first()
    if not session:
        raise Http404("call not found")

    normalized_to = _normalize_phone_number(session.to_number)
    if not normalized_to or normalized_to not in allowed_numbers:
        raise Http404("call not found or access denied")
    return session


def _retell_turns_from_payload(payload):
    if not isinstance(payload, dict):
        return []
    turns = payload.get("turns")
    if turns is None:
        turns = payload.get("transcript")
    if isinstance(turns, dict):
        turns = turns.get("turns") or turns.get("transcript") or [turns]
    if not isinstance(turns, list):
        turns = [payload] if payload.get("text") or payload.get("content") else []

    normalized = []
    for index, item in enumerate(turns):
        if not isinstance(item, dict):
            continue
        text = item.get("text") or item.get("content") or item.get("transcript")
        if not isinstance(text, str) or not text.strip():
            continue
        raw_role = str(item.get("role") or item.get("speaker") or "").lower()
        if raw_role not in {"agent", "assistant", "ai", "user", "caller"}:
            continue
        role = TranscriptTurn.Role.AGENT if raw_role in {"agent", "assistant", "ai"} else TranscriptTurn.Role.USER
        sequence = item.get("sequence")
        try:
            sequence = int(sequence)
        except (TypeError, ValueError):
            sequence = index + 1
        normalized.append({"sequence": max(1, sequence), "role": role, "text": text.strip()})
    return normalized


def _is_structured_retell_event(text):
    """Identify tool payloads already saved by older monitor code."""
    if not isinstance(text, str) or not text.lstrip().startswith(("{", "[")):
        return False
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return False
    if not isinstance(value, dict):
        return False
    return bool(
        {"hours", "reason_code", "source", "override_name"}.intersection(value)
        or value.get("tool_call")
        or value.get("node_transition")
    )


@require_POST
@login_required
def save_live_transcript(request, call_id: str):
    """Persist Retell monitor transcript snapshots for authorized viewers."""
    session = _authorized_live_session(request.user, call_id)
    if session.provider != CallSession.Provider.RETELL:
        return JsonResponse({"ok": False, "error": "Not a Retell live call"}, status=400)

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JsonResponse({"ok": False, "error": "Invalid JSON"}, status=400)

    extracted_name = clean_caller_name(payload.get("caller_name"))
    if extracted_name and session.caller_name_source != "ghl_contact":
        session.caller_name = extracted_name
        session.caller_name_source = "retell_tool"
        session.save(update_fields=["caller_name", "caller_name_source", "updated_at"])

    turns = _retell_turns_from_payload(payload)
    if not turns:
        return JsonResponse({"ok": True, "saved": 0})

    saved = 0
    with transaction.atomic():
        for item in turns:
            dedupe_hash = hashlib.sha256(
                f"{item['role']}|{item['text']}".encode("utf-8")
            ).hexdigest()
            turn, created = TranscriptTurn.objects.update_or_create(
                call=session,
                sequence=item["sequence"],
                defaults={
                    "role": item["role"],
                    "text": item["text"],
                    "dedupe_hash": dedupe_hash,
                },
            )
            saved += 1
            async_to_sync(publish)(
                call_id,
                "turn" if created else "turn_update",
                {
                    "call_id": call_id,
                    "sequence": turn.sequence,
                    "role": turn.role,
                    "text": turn.text,
                    "created_at": turn.created_at.isoformat() if turn.created_at else None,
                },
                event_id=turn.sequence,
            )

    return JsonResponse({"ok": True, "saved": saved})
