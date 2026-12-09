"""GoHighLevel API helpers for owner-agent context and approved replies."""

import os
import re
from typing import Any

import requests
from django.conf import settings


class GHLAPIError(RuntimeError):
    """Raised when a GoHighLevel API request cannot be completed."""


def _request(
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    token_env_var: str = "",
) -> dict[str, Any]:
    if token_env_var and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", token_env_var):
        raise GHLAPIError("Invalid GHL token environment variable name.")

    api_key = (
        os.environ.get(token_env_var, "")
        if token_env_var
        else getattr(settings, "GHL_API_KEY", "")
    )
    if not api_key:
        configured_name = token_env_var or "GHL_API_KEY"
        raise GHLAPIError(f"{configured_name} is not configured.")

    base_url = getattr(
        settings,
        "GHL_API_BASE_URL",
        "https://services.leadconnectorhq.com",
    ).rstrip("/")
    timeout = int(getattr(settings, "GHL_API_TIMEOUT_SECONDS", 10))

    try:
        response = requests.request(
            method,
            f"{base_url}/{path.lstrip('/')}",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Version": getattr(settings, "GHL_API_VERSION", "v3"),
                "Accept": "application/json",
            },
            params=params or {},
            json=json_body,
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise GHLAPIError(f"GoHighLevel request failed: {exc}") from exc

    if response.status_code < 200 or response.status_code >= 300:
        detail = response.text[:500].replace("\n", " ")
        raise GHLAPIError(
            f"GoHighLevel returned HTTP {response.status_code}: {detail}"
        )

    try:
        payload = response.json()
    except ValueError as exc:
        raise GHLAPIError("GoHighLevel returned invalid JSON.") from exc

    if not isinstance(payload, dict):
        raise GHLAPIError("GoHighLevel returned an invalid response object.")
    return payload


def lookup_contact_by_phone(
    *,
    ghl_location_id: str,
    phone: str,
    token_env_var: str = "",
) -> list[dict[str, Any]]:
    """Find GHL contacts matching a phone number within one sub-account."""

    if not ghl_location_id:
        raise GHLAPIError("A GHL location ID is required for contact lookup.")
    if not phone:
        raise GHLAPIError("A phone number is required for contact lookup.")

    payload = _request(
        "GET",
        "/contacts/lookup",
        params={"locationId": ghl_location_id, "phone": phone},
        token_env_var=token_env_var,
    )
    contacts = payload.get("contacts", [])
    return contacts if isinstance(contacts, list) else []


def search_contact_conversations(
    *,
    ghl_location_id: str,
    contact_id: str,
    limit: int = 20,
    token_env_var: str = "",
) -> list[dict[str, Any]]:
    """Find conversations belonging to a contact within one sub-account."""

    if not ghl_location_id:
        raise GHLAPIError("A GHL location ID is required for conversation search.")
    if not contact_id:
        raise GHLAPIError("A GHL contact ID is required for conversation search.")

    payload = _request(
        "GET",
        "/conversations/search",
        params={
            "locationId": ghl_location_id,
            "contactId": contact_id,
            "status": "all",
            "sort": "desc",
            "sortBy": "last_message_date",
            "limit": max(1, min(int(limit), 100)),
        },
        token_env_var=token_env_var,
    )
    conversations = payload.get("conversations", [])
    return conversations if isinstance(conversations, list) else []


def get_conversation_messages(
    *,
    conversation_id: str,
    limit: int = 20,
    last_message_id: str = "",
    token_env_var: str = "",
) -> dict[str, Any]:
    """Fetch one page of messages from a GHL conversation."""

    if not conversation_id:
        raise GHLAPIError("A GHL conversation ID is required to fetch messages.")

    params: dict[str, Any] = {"limit": max(1, min(int(limit), 100))}
    if last_message_id:
        params["lastMessageId"] = last_message_id

    return _request(
        "GET",
        f"/conversations/{conversation_id}/messages",
        params=params,
        token_env_var=token_env_var,
    )


def get_contact_communication(
    *,
    ghl_location_id: str,
    phone: str,
    limit: int = 20,
    token_env_var: str = "",
) -> dict[str, Any]:
    """Resolve a phone number and return its latest GHL conversation context."""

    contacts = lookup_contact_by_phone(
        ghl_location_id=ghl_location_id,
        phone=phone,
        token_env_var=token_env_var,
    )
    if not contacts:
        return {
            "contact": None,
            "conversation_summaries": [],
            "messages": [],
        }

    if len(contacts) > 1:
        return {
            "contact": None,
            "contact_candidates": [
                {
                    "id": contact.get("id"),
                    "name": contact.get("name") or contact.get("contactName") or "",
                    "phone": contact.get("phone") or "",
                }
                for contact in contacts[:5]
            ],
            "conversation_summaries": [],
            "messages": [],
        }

    contact = contacts[0]
    contact_id = str(contact.get("id") or "")
    conversations = search_contact_conversations(
        ghl_location_id=ghl_location_id,
        contact_id=contact_id,
        limit=5,
        token_env_var=token_env_var,
    )
    if not conversations:
        return {
            "contact": {
                "id": contact_id,
                "name": contact.get("name") or contact.get("contactName") or "",
                "phone": contact.get("phone") or phone,
            },
            "conversation_summaries": [],
            "messages": [],
        }

    latest_conversation = conversations[0]
    conversation_id = str(latest_conversation.get("id") or "")
    messages_payload = get_conversation_messages(
        conversation_id=conversation_id,
        limit=limit,
        token_env_var=token_env_var,
    )
    messages_container = messages_payload.get("messages", {})
    messages = (
        messages_container.get("messages", [])
        if isinstance(messages_container, dict)
        else []
    )

    return {
        "contact": {
            "id": contact_id,
            "name": contact.get("name") or contact.get("contactName") or "",
            "phone": contact.get("phone") or phone,
        },
        "conversation_summaries": [
            {
                "id": conversation.get("id"),
                "type": conversation.get("type"),
                "last_message_body": conversation.get("lastMessageBody") or "",
                "last_message_type": conversation.get("lastMessageType") or "",
                "unread_count": conversation.get("unreadCount", 0),
            }
            for conversation in conversations
        ],
        "messages": [
            {
                "id": message.get("id"),
                "message_type": message.get("messageType") or "",
                "direction": message.get("direction") or "",
                "date_added": message.get("dateAdded") or "",
                "body": message.get("body") or "",
                "status": message.get("status") or "",
                "user_id": str(message.get("userId") or message.get("user_id") or ""),
                "user_name": (
                    message.get("userName")
                    or message.get("user_name")
                    or ""
                ),
                "source": message.get("source") or "",
                "thread_id": (
                    ((message.get("meta") or {}).get("email") or {}).get("threadId")
                    or ""
                ),
            }
            for message in messages
        ],
        "next_page": bool(
            messages_container.get("nextPage")
            if isinstance(messages_container, dict)
            else False
        ),
    }


def send_contact_message(
    *,
    contact_id: str,
    channel: str,
    message: str,
    token_env_var: str = "",
    subject: str = "",
    reply_message_id: str = "",
    thread_id: str = "",
) -> dict[str, Any]:
    """Send an approved outbound message to an existing GHL contact."""

    normalized_channel = str(channel or "").strip().upper()
    if normalized_channel not in {"SMS", "EMAIL"}:
        raise GHLAPIError("GHL replies currently support SMS or Email only.")
    if not contact_id:
        raise GHLAPIError("A GHL contact ID is required to send a message.")
    if not str(message or "").strip():
        raise GHLAPIError("A message body is required to send a message.")
    if normalized_channel == "EMAIL" and not str(subject or "").strip():
        raise GHLAPIError("An email subject is required to send an email reply.")

    payload: dict[str, Any] = {
        "type": normalized_channel,
        "contactId": contact_id,
        "message": str(message).strip(),
        "status": "pending",
    }
    if normalized_channel == "EMAIL":
        payload["subject"] = str(subject).strip()
        payload["emailReplyMode"] = "reply"
        if reply_message_id:
            payload["replyMessageId"] = reply_message_id
        if thread_id:
            payload["threadId"] = thread_id

    return _request(
        "POST",
        "/conversations/messages",
        json_body=payload,
        token_env_var=token_env_var,
    )
