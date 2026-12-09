from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.test import override_settings
from django.test import SimpleTestCase

from .models import OwnerAgentAssessment
from .services.assessment import apply_communication_review, assess_call
from .services.digest_preview import _compose_message
from .services.ghl_owner_sms import (
    GHLOwnerSMSDeliveryError,
    build_owner_sms_payload,
    send_owner_sms,
)
from .services.ghl_client import (
    get_contact_communication,
    get_conversation_messages,
    lookup_contact_by_phone,
    send_contact_message,
    search_contact_conversations,
)
from .services.owner_inbox import _extract_fields, valid_inbound_token
from .services.digest_context import context_call_matches, search_digest_calls
from .services.owner_conversation import answer_owner_message, chunk_transcript
from .services.digest_rewrite import rewrite_digest_message
from .services.ghl_digest_review import (
    AUTOMATIC_ONLY,
    COMMUNICATION_IN_PROGRESS,
    review_private_event_communication,
)
from .services.openai_analysis import normalize_analysis_output
from .services.sms_chunking import split_sms_body


class OwnerAgentAssessmentTests(SimpleTestCase):
    evaluation_time = datetime(2026, 11, 6, 10, 0, tzinfo=ZoneInfo("America/Detroit"))

    def make_call(self, **overrides):
        values = {
            "host_status": "needs_action",
            "handled_at": None,
            "display_category": "reservation",
            "disposition": None,
            "created_at": datetime(2026, 11, 5, 18, 0, tzinfo=ZoneInfo("America/Detroit")),
            "variables": {},
            "summary": "",
            "notes": "",
            "from_number": "+17347527463",
            "transcripts": [{"user": "user", "text": "I need help"}],
            "full_transcript": "user: I need help",
            "location": SimpleNamespace(timezone="America/Detroit"),
        }
        values.update(overrides)
        return SimpleNamespace(**values)

    def make_analysis(self, **overrides):
        values = {
            "meaningful_conversation": True,
            "workflow": "reservation_new",
            "reservation_date": None,
            "reservation_time": None,
            "guest_count": None,
            "future_commitment": False,
            "booking_link_sent": False,
            "kitchen_share_completed": False,
            "details_shared_with_manager": False,
            "manager_review_required": False,
            "customer_waiting_confirmation": False,
        }
        values.update(overrides)
        return SimpleNamespace(**values)

    def test_hosthub_handled_always_wins(self):
        call = self.make_call(
            host_status="resolved",
            variables={"date": "12/12/2026", "time": "7 PM"},
        )

        result = assess_call(call, evaluation_time=self.evaluation_time)

        self.assertEqual(result.status, OwnerAgentAssessment.Status.HANDLED)
        self.assertEqual(result.reason, OwnerAgentAssessment.Reason.HOSTHUB_HANDLED)

    def test_future_reservation_needs_attention(self):
        call = self.make_call(
            variables={"date": "12/12/2026", "time": "7 PM", "guests": "4"},
        )

        result = assess_call(call, evaluation_time=self.evaluation_time)

        self.assertEqual(result.status, OwnerAgentAssessment.Status.NEEDS_ATTENTION)
        self.assertEqual(result.reason, OwnerAgentAssessment.Reason.FUTURE_RESERVATION)
        self.assertEqual(result.basis["guest_count"], 4)

    def test_past_reservation_is_context_only(self):
        call = self.make_call(
            variables={"date": "11/05/2026", "time": "7 PM", "guests": "4"},
        )

        result = assess_call(call, evaluation_time=self.evaluation_time)

        self.assertEqual(result.status, OwnerAgentAssessment.Status.CONTEXT_ONLY)
        self.assertEqual(result.reason, OwnerAgentAssessment.Reason.PAST_RESERVATION)

    def test_same_day_future_reservation_is_attention_item(self):
        call = self.make_call(
            variables={"date": "11/06/2026", "time": "7 PM", "guests": "4"},
        )

        result = assess_call(call, evaluation_time=self.evaluation_time)

        self.assertEqual(result.status, OwnerAgentAssessment.Status.NEEDS_ATTENTION)
        self.assertEqual(result.reason, OwnerAgentAssessment.Reason.FUTURE_RESERVATION)

    def test_small_future_reservation_with_booking_link_is_context_only(self):
        call = self.make_call(
            variables={"date": "12/12/2026", "time": "7 PM", "guests": "4"},
        )
        analysis = self.make_analysis(
            reservation_date=datetime(2026, 12, 12).date(),
            reservation_time=datetime.strptime("19:00", "%H:%M").time(),
            guest_count=4,
            booking_link_sent=True,
            future_commitment=True,
        )

        result = assess_call(
            call,
            evaluation_time=self.evaluation_time,
            analysis=analysis,
        )

        self.assertEqual(result.status, OwnerAgentAssessment.Status.CONTEXT_ONLY)
        self.assertEqual(result.reason, OwnerAgentAssessment.Reason.BOOKING_LINK_SENT)

    def test_large_future_reservation_needs_manager_attention(self):
        call = self.make_call(variables={})
        analysis = self.make_analysis(
            reservation_date=datetime(2026, 12, 12).date(),
            reservation_time=datetime.strptime("19:00", "%H:%M").time(),
            guest_count=9,
            manager_review_required=True,
            customer_waiting_confirmation=True,
            future_commitment=True,
        )

        result = assess_call(
            call,
            evaluation_time=self.evaluation_time,
            analysis=analysis,
        )

        self.assertEqual(result.status, OwnerAgentAssessment.Status.NEEDS_ATTENTION)
        self.assertEqual(result.reason, OwnerAgentAssessment.Reason.FUTURE_RESERVATION)

    def test_carryout_with_kitchen_handoff_is_context_only(self):
        call = self.make_call(
            display_category="carryout",
            variables={},
            full_transcript=(
                "user: I want a carryout order\n"
                "assistant: I've successfully shared your order with the kitchen and they've already started preparing it."
            ),
        )
        analysis = self.make_analysis(
            workflow="carryout",
            kitchen_share_completed=True,
        )

        result = assess_call(
            call,
            evaluation_time=self.evaluation_time,
            analysis=analysis,
        )

        self.assertEqual(result.status, OwnerAgentAssessment.Status.CONTEXT_ONLY)
        self.assertEqual(
            result.reason,
            OwnerAgentAssessment.Reason.CARRYOUT_SHARED_WITH_KITCHEN,
        )

    def test_carryout_handoff_can_be_detected_without_llm_analysis(self):
        call = self.make_call(
            display_category="carryout",
            variables={},
            full_transcript=(
                "user: Carry out.\n"
                "assistant: I've successfully shared your order with the kitchen "
                "and they've already started preparing it."
            ),
        )

        result = assess_call(call, evaluation_time=self.evaluation_time)

        self.assertEqual(result.status, OwnerAgentAssessment.Status.CONTEXT_ONLY)
        self.assertEqual(
            result.reason,
            OwnerAgentAssessment.Reason.CARRYOUT_SHARED_WITH_KITCHEN,
        )

    def test_carryout_without_kitchen_handoff_needs_attention(self):
        call = self.make_call(display_category="carryout", variables={})
        analysis = self.make_analysis(
            workflow="carryout",
            kitchen_share_completed=False,
        )

        result = assess_call(
            call,
            evaluation_time=self.evaluation_time,
            analysis=analysis,
        )

        self.assertEqual(result.status, OwnerAgentAssessment.Status.NEEDS_ATTENTION)
        self.assertEqual(result.reason, OwnerAgentAssessment.Reason.INCOMPLETE_CARRYOUT)

    def test_same_day_change_needs_attention_even_if_time_has_passed(self):
        call = self.make_call(variables={})
        analysis = self.make_analysis(
            workflow="reservation_change",
            reservation_date=datetime(2026, 11, 6).date(),
            reservation_time=datetime.strptime("09:00", "%H:%M").time(),
            customer_waiting_confirmation=True,
        )

        result = assess_call(
            call,
            evaluation_time=self.evaluation_time,
            analysis=analysis,
        )

        self.assertEqual(result.status, OwnerAgentAssessment.Status.NEEDS_ATTENTION)
        self.assertEqual(result.reason, OwnerAgentAssessment.Reason.FUTURE_RESERVATION)

    def test_past_private_event_is_context_only(self):
        call = self.make_call(
            display_category="private_events",
            variables={"date": "11/05/2026"},
        )
        analysis = self.make_analysis(
            workflow="private_event_new",
            reservation_date=datetime(2026, 11, 5).date(),
            details_shared_with_manager=True,
            manager_review_required=True,
        )

        result = assess_call(
            call,
            evaluation_time=self.evaluation_time,
            analysis=analysis,
        )

        self.assertEqual(result.status, OwnerAgentAssessment.Status.CONTEXT_ONLY)
        self.assertEqual(result.reason, OwnerAgentAssessment.Reason.PAST_COMMITMENT)

    def test_call_with_no_user_speech_is_context_only(self):
        call = self.make_call(
            transcripts=[{"user": "agent", "text": "Hello"}],
            full_transcript="assistant: Hello",
            variables={"date": "12/12/2026"},
        )

        result = assess_call(call, evaluation_time=self.evaluation_time)

        self.assertEqual(result.status, OwnerAgentAssessment.Status.CONTEXT_ONLY)
        self.assertEqual(result.reason, OwnerAgentAssessment.Reason.SILENT_CALL)

    def test_private_event_without_human_communication_needs_owner_attention(self):
        call = self.make_call(display_category="private_events")
        base_result = assess_call(call, evaluation_time=self.evaluation_time)

        result = apply_communication_review(
            base_result,
            {"status": "automatic_only", "summary": "Only the standard automated GHL communication was found."},
        )

        self.assertEqual(result.status, OwnerAgentAssessment.Status.NEEDS_ATTENTION)
        self.assertEqual(result.reason, OwnerAgentAssessment.Reason.PRIVATE_EVENT_OWNER_ATTENTION)

    def test_private_event_with_human_communication_is_context_only(self):
        call = self.make_call(display_category="private_events")
        base_result = assess_call(call, evaluation_time=self.evaluation_time)

        result = apply_communication_review(
            base_result,
            {"status": "communication_in_progress", "summary": "Events Manager sent an email."},
        )

        self.assertEqual(result.status, OwnerAgentAssessment.Status.CONTEXT_ONLY)
        self.assertEqual(
            result.reason,
            OwnerAgentAssessment.Reason.PRIVATE_EVENT_COMMUNICATION_IN_PROGRESS,
        )

    def test_callback_request_needs_attention_without_reservation_date(self):
        call = self.make_call(
            display_category="leave_message",
            summary="Caller requested a manager callback.",
            variables={},
        )

        result = assess_call(call, evaluation_time=self.evaluation_time)

        self.assertEqual(result.status, OwnerAgentAssessment.Status.NEEDS_ATTENTION)
        self.assertEqual(result.reason, OwnerAgentAssessment.Reason.FUTURE_CALLBACK)

    def test_digest_message_prioritizes_attention_and_summarizes_context(self):
        message = _compose_message(
            total_calls=10,
            handled_calls=7,
            unhandled_calls=3,
            attention_items=[
                {
                    "user_name": "Maria",
                    "phone_number": "(734) 752-7463",
                    "summary": "Maria requested a reservation for December 12 at 7 PM.",
                }
            ],
            context_items=[
                {"reason": "silent_call"},
                {"reason": "silent_call"},
            ],
        )

        self.assertIn("Yesterday you received 10 calls.", message)
        self.assertTrue(message.startswith("Hello Dear Owner\n\n"))
        self.assertIn("3 were not marked handled, but only 1 may need attention:", message)
        self.assertIn(
            "1. Maria (734) 752-7463 requested a reservation for December 12 at 7 PM.",
            message,
        )
        self.assertIn("For context, the other 2 unhandled calls:", message)
        self.assertIn("2 unhandled calls contained no meaningful customer conversation.", message)

    def test_digest_message_explains_private_event_communication_context(self):
        message = _compose_message(
            total_calls=1,
            handled_calls=0,
            unhandled_calls=1,
            attention_items=[],
            context_items=[
                {
                    "user_name": "Mary Lou",
                    "reason": OwnerAgentAssessment.Reason.PRIVATE_EVENT_COMMUNICATION_IN_PROGRESS,
                    "communication_review": {
                        "summary": (
                            "Communication is already in progress in GHL; the HostHub call "
                            "remains unhandled. Events Manager sent an email on Dec 8."
                        ),
                    },
                }
            ],
        )

        self.assertIn("Communication is already in progress in GHL", message)
        self.assertIn("Events Manager sent an email", message)
        self.assertIn("For context", message)

    def test_digest_message_separates_multiple_locations(self):
        message = _compose_message(
            total_calls=13,
            handled_calls=10,
            unhandled_calls=3,
            attention_items=[],
            context_items=[],
            location_breakdown=[
                {
                    "location_name": "160 Main",
                    "total_calls": 8,
                    "handled_calls": 5,
                    "unhandled_calls": 3,
                    "attention_calls": 2,
                    "context_calls": 1,
                    "attention_items": [
                        {
                            "user_name": "Sarah",
                            "phone_number": "(419) 367-4234",
                            "summary": "Sarah requested a reservation.",
                        },
                        {
                            "user_name": "Autumn",
                            "phone_number": "(313) 422-5630",
                            "summary": "Autumn asked about a private event.",
                        },
                    ],
                    "context_items": [{"reason": "silent_call"}],
                },
                {
                    "location_name": "Sapori",
                    "total_calls": 5,
                    "handled_calls": 5,
                    "unhandled_calls": 0,
                    "attention_calls": 0,
                    "context_calls": 0,
                    "attention_items": [],
                    "context_items": [],
                },
            ],
        )

        self.assertIn("Yesterday you received 13 calls across 2 locations.", message)
        self.assertIn("160 Main:\n8 calls.", message)
        self.assertIn("5 were marked handled in HostHub.", message)
        self.assertIn("Sapori:\n5 calls.", message)
        self.assertIn("There were no unhandled calls.", message)

    def test_digest_message_includes_location_with_no_calls(self):
        message = _compose_message(
            total_calls=3,
            handled_calls=3,
            unhandled_calls=0,
            attention_items=[],
            context_items=[],
            location_breakdown=[
                {
                    "location_name": "160 Main",
                    "total_calls": 3,
                    "handled_calls": 3,
                    "unhandled_calls": 0,
                    "attention_calls": 0,
                    "context_calls": 0,
                    "attention_items": [],
                    "context_items": [],
                },
                {
                    "location_name": "Sapori",
                    "total_calls": 0,
                    "handled_calls": 0,
                    "unhandled_calls": 0,
                    "attention_calls": 0,
                    "context_calls": 0,
                    "attention_items": [],
                    "context_items": [],
                },
            ],
        )

        self.assertIn("Sapori:\nNo calls yesterday.", message)
        self.assertNotIn("Sapori:\n0 calls.", message)

    def test_digest_sms_body_is_split_under_1600_characters(self):
        message = "Hello Dear Owner\n\n" + ("160 Main: reservation update.\n" * 100)

        parts = split_sms_body(message)

        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(part) <= 1600 for part in parts))
        self.assertEqual(
            "".join(parts).replace(" ", "").replace("\n", ""),
            message.replace(" ", "").replace("\n", ""),
        )

    def test_openai_analysis_can_enrich_missing_future_reservation_fields(self):
        call = self.make_call(variables={})
        analysis = normalize_analysis_output(
            {
                "meaningful_conversation": True,
                "intent": "reservation_request",
                "reservation_date": "2026-12-12",
                "reservation_time": "19:00",
                "guest_count": 4,
                "future_commitment": True,
                "customer_request": "Requested a reservation.",
                "normalized_summary": "Maria requested a reservation for four on December 12 at 7 PM.",
                "confidence": 0.97,
            },
            input_snapshot={"call_id": "call-1"},
            model_name="gpt-6-luna",
        )

        result = assess_call(
            call,
            evaluation_time=self.evaluation_time,
            analysis=analysis,
        )

        self.assertEqual(result.status, OwnerAgentAssessment.Status.NEEDS_ATTENTION)
        self.assertEqual(result.reason, OwnerAgentAssessment.Reason.FUTURE_RESERVATION)
        self.assertEqual(result.basis["reservation_date"], "2026-12-12")

    def test_openai_shortens_unbounded_classification_text_for_database_fields(self):
        result = normalize_analysis_output(
            {
                "meaningful_conversation": True,
                "intent": "I" * 200,
                "workflow": "W" * 200,
                "reservation_date": "",
                "reservation_time": "",
                "guest_count": 0,
                "future_commitment": False,
                "booking_link_sent": False,
                "kitchen_share_completed": False,
                "details_shared_with_manager": False,
                "manager_review_required": False,
                "customer_waiting_confirmation": False,
                "customer_request": "",
                "normalized_summary": "",
                "confidence": 0.5,
            },
            input_snapshot={},
            model_name="gpt-6-luna",
        )

        self.assertEqual(len(result.intent), 80)
        self.assertEqual(len(result.workflow), 80)


class GHLDigestReviewTests(SimpleTestCase):
    def make_call(self):
        return SimpleNamespace(
            from_number="+17347527463",
            created_at=datetime(2026, 12, 8, 12, 0, tzinfo=ZoneInfo("UTC")),
            location=SimpleNamespace(
                ghl_location_id="location-1",
                ghl_api_token_env_var="GHL_SAPORI_TOKEN",
            ),
        )

    @patch("owner_agent.services.ghl_digest_review.get_contact_communication")
    def test_human_staff_message_marks_communication_in_progress(self, get_communication):
        get_communication.return_value = {
            "contact": {"id": "contact-1", "name": "Mary Lou"},
            "messages": [
                {
                    "id": "automatic-1",
                    "message_type": "TYPE_SMS",
                    "direction": "outbound",
                    "date_added": "2026-12-08T12:01:00Z",
                    "body": "Thank you for contacting us about a private event.",
                    "user_id": "",
                    "user_name": "",
                },
                {
                    "id": "human-1",
                    "message_type": "TYPE_EMAIL",
                    "direction": "outbound",
                    "date_added": "2026-12-08T13:00:00Z",
                    "body": "Hi Mary, I am reviewing the details with our events team.",
                    "user_id": "staff-1",
                    "user_name": "Events Manager",
                },
            ],
        }

        result = review_private_event_communication(self.make_call())

        self.assertEqual(result["status"], COMMUNICATION_IN_PROGRESS)
        self.assertIn("Events Manager", result["summary"])
        self.assertEqual(result["evidence_message_id"], "human-1")
        self.assertEqual(result["automatic_message_count"], 1)

    @patch("owner_agent.services.ghl_digest_review.get_contact_communication")
    def test_automatic_message_does_not_count_as_human_communication(self, get_communication):
        get_communication.return_value = {
            "contact": {"id": "contact-1", "name": "Mary Lou"},
            "messages": [
                {
                    "id": "automatic-1",
                    "message_type": "TYPE_SMS",
                    "direction": "outbound",
                    "date_added": "2026-12-08T12:01:00Z",
                    "body": "Thank you for contacting us about a private event.",
                    "user_id": "",
                    "user_name": "",
                },
            ],
        }

        result = review_private_event_communication(self.make_call())

        self.assertEqual(result["status"], AUTOMATIC_ONLY)
        self.assertEqual(result["human_message_count"], 0)


class GHLOwnerSMSTests(SimpleTestCase):
    def test_owner_sms_payload_contains_digest_context_and_normalized_phone(self):
        payload = build_owner_sms_payload(
            account_id=1,
            digest_id=22,
            report_date=datetime(2026, 11, 8).date(),
            owner_phone_number="(734) 752-7463",
            message_body="Hello Dear Owner",
            ghl_contact_id="contact-1",
            ghl_location_id="location-1",
        )

        self.assertEqual(payload["phone"], "+17347527463")
        self.assertEqual(payload["digest_id"], 22)
        self.assertEqual(payload["report_date"], "2026-11-08")
        self.assertEqual(payload["message"], "Hello Dear Owner")

    @override_settings(GHL_OWNER_AGENT_SMS_WEBHOOK_URL="https://example.test/owner-sms")
    @patch("owner_agent.services.ghl_owner_sms.requests.post")
    def test_owner_sms_sender_returns_provider_message_id(self, post):
        post.return_value.status_code = 200
        post.return_value.json.return_value = {"message_id": "ghl-123"}
        post.return_value.text = ""

        result = send_owner_sms({"phone": "+17347527463", "message": "Hello Dear Owner"})

        self.assertEqual(result.message_id, "ghl-123")
        post.assert_called_once_with(
            "https://example.test/owner-sms",
            json={"phone": "+17347527463", "message": "Hello Dear Owner"},
            timeout=10,
        )

    @override_settings(GHL_OWNER_AGENT_SMS_WEBHOOK_URL="")
    def test_owner_sms_sender_requires_webhook_configuration(self):
        with self.assertRaises(GHLOwnerSMSDeliveryError):
            send_owner_sms({"phone": "+17347527463", "message": "Hello Dear Owner"})


class GHLClientTests(SimpleTestCase):
    @override_settings(GHL_API_KEY="ghl-api-key")
    @patch("owner_agent.services.ghl_client.requests.request")
    def test_lookup_contact_uses_location_id_and_api_headers(self, request):
        request.return_value.status_code = 200
        request.return_value.json.return_value = {
            "contacts": [{"id": "contact-1", "locationId": "location-1"}]
        }
        request.return_value.text = ""

        contacts = lookup_contact_by_phone(
            ghl_location_id="location-1",
            phone="+17347527463",
        )

        self.assertEqual(contacts[0]["id"], "contact-1")
        request.assert_called_once()
        call = request.call_args
        self.assertEqual(call.args[:2], ("GET", "https://services.leadconnectorhq.com/contacts/lookup"))
        self.assertEqual(call.kwargs["params"], {
            "locationId": "location-1",
            "phone": "+17347527463",
        })
        self.assertEqual(call.kwargs["headers"]["Authorization"], "Bearer ghl-api-key")
        self.assertEqual(call.kwargs["headers"]["Version"], "v3")

    @override_settings(GHL_API_KEY="ghl-api-key")
    @patch("owner_agent.services.ghl_client.requests.request")
    def test_conversation_helpers_use_contact_and_conversation_ids(self, request):
        request.return_value.status_code = 200
        request.return_value.json.side_effect = [
            {"conversations": [{"id": "conversation-1"}]},
            {"messages": {"messages": [{"id": "message-1"}]}},
        ]
        request.return_value.text = ""

        conversations = search_contact_conversations(
            ghl_location_id="location-1",
            contact_id="contact-1",
        )
        messages = get_conversation_messages(conversation_id="conversation-1")

        self.assertEqual(conversations[0]["id"], "conversation-1")
        self.assertEqual(messages["messages"]["messages"][0]["id"], "message-1")
        self.assertEqual(request.call_count, 2)

    @patch("owner_agent.services.ghl_client.get_conversation_messages")
    @patch("owner_agent.services.ghl_client.search_contact_conversations")
    @patch("owner_agent.services.ghl_client.lookup_contact_by_phone")
    def test_contact_communication_returns_latest_messages(
        self,
        lookup_contact,
        search_conversations,
        get_messages,
    ):
        lookup_contact.return_value = [
            {
                "id": "contact-1",
                "name": "Sarah Guest",
                "phone": "+17347527463",
            }
        ]
        search_conversations.return_value = [
            {
                "id": "conversation-1",
                "type": "TYPE_PHONE",
                "lastMessageBody": "We will call you back.",
                "lastMessageType": "TYPE_SMS",
                "unreadCount": 0,
            }
        ]
        get_messages.return_value = {
            "messages": {
                "nextPage": False,
                "messages": [
                    {
                        "id": "message-1",
                        "messageType": "TYPE_SMS",
                        "direction": "outbound",
                        "dateAdded": "2026-12-03T15:00:00Z",
                        "body": "We will call you back.",
                        "status": "delivered",
                    }
                ],
            }
        }

        result = get_contact_communication(
            ghl_location_id="location-1",
            phone="+17347527463",
        )

        self.assertEqual(result["contact"]["name"], "Sarah Guest")
        self.assertEqual(result["messages"][0]["body"], "We will call you back.")
        self.assertFalse(result["next_page"])

    @override_settings(GHL_API_KEY="ghl-api-key")
    @patch("owner_agent.services.ghl_client.requests.request")
    def test_send_contact_message_posts_to_the_guest_contact(self, request):
        request.return_value.status_code = 200
        request.return_value.json.return_value = {
            "conversationId": "conversation-1",
            "messageId": "message-2",
        }
        request.return_value.text = ""

        result = send_contact_message(
            contact_id="contact-1",
            channel="SMS",
            message="Your reservation is confirmed.",
        )

        self.assertEqual(result["messageId"], "message-2")
        call = request.call_args
        self.assertEqual(call.args[:2], ("POST", "https://services.leadconnectorhq.com/conversations/messages"))
        self.assertEqual(call.kwargs["json"], {
            "type": "SMS",
            "contactId": "contact-1",
            "message": "Your reservation is confirmed.",
            "status": "pending",
        })


class OwnerInboxParsingTests(SimpleTestCase):
    def test_owner_reply_fields_support_nested_highlevel_payload(self):
        fields = _extract_fields(
            {
                "id": "inbound-123",
                "contact": {"id": "contact-1", "phone": "+17347527463"},
                "message": {"body": "What was Sarah's call about?"},
                "receivedAt": "2026-11-09T15:05:00Z",
            }
        )

        self.assertEqual(fields["message_id"], "inbound-123")
        self.assertEqual(fields["contact_id"], "contact-1")
        self.assertEqual(fields["phone"], "+17347527463")
        self.assertEqual(fields["body"], "What was Sarah's call about?")

    def test_inbound_token_requires_exact_match(self):
        self.assertTrue(valid_inbound_token("secret", "secret"))
        self.assertFalse(valid_inbound_token("secret", "different"))

    def test_owner_reply_can_derive_a_stable_id_without_ghl_message_id(self):
        first = _extract_fields(
            {
                "contact_id": "contact-1",
                "phone": "+17347527463",
                "message": "What was Sarah's call about?",
            }
        )
        second = _extract_fields(
            {
                "contact_id": "contact-1",
                "phone": "+17347527463",
                "message": "What was Sarah's call about?",
            }
        )

        from .services.owner_inbox import _stable_message_id

        self.assertEqual(_stable_message_id(first), _stable_message_id(second))


class DigestContextTests(SimpleTestCase):
    def setUp(self):
        self.context = {
            "scope": "owner_daily_digest",
            "digest_id": 8,
            "calls": [
                {
                    "call_id": 3013,
                    "bland_call_id": "bland-3013",
                    "user_name": "Sarah Domina",
                    "phone_number": "+14193674234",
                    "display_category": "reservation",
                    "summary": "Sarah requested a reservation for 11 guests.",
                    "assessment_reason": "future_reservation",
                },
                {
                    "call_id": 3014,
                    "bland_call_id": "bland-3014",
                    "user_name": "Autumn Waters",
                    "phone_number": "+13134225630",
                    "display_category": "private_events",
                    "summary": "Autumn asked about private party minimums.",
                    "assessment_reason": "future_commitment",
                },
            ],
        }

    def test_search_is_limited_to_active_digest_calls(self):
        matches = search_digest_calls(self.context, "Sarah")

        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["call_id"], 3013)

    def test_call_match_includes_summary_and_call_id(self):
        self.assertTrue(context_call_matches(self.context["calls"][0], "11 guests"))
        self.assertTrue(context_call_matches(self.context["calls"][0], "3013"))
        self.assertFalse(context_call_matches(self.context["calls"][0], "Autumn"))


class OwnerConversationTests(SimpleTestCase):
    def test_transcript_is_split_into_ordered_sms_sized_parts(self):
        transcript = "assistant: hello\n" + ("user: details\n" * 120)

        parts = chunk_transcript(transcript, chunk_size=100)

        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(part) <= 100 for part in parts))
        self.assertEqual("\n".join(parts).replace("\n", ""), transcript.replace("\n", ""))

    @override_settings(OPENAI_API_KEY="test-key")
    @patch("owner_agent.services.owner_conversation._execute_tool")
    @patch("owner_agent.services.owner_conversation._api_response")
    @patch("owner_agent.services.owner_conversation.build_message_context")
    def test_conversation_runs_read_only_tool_then_returns_sms_answer(
        self,
        build_context,
        api_response,
        execute_tool,
    ):
        build_context.return_value = {"digest_id": 8, "calls": []}
        execute_tool.return_value = {
            "call_id": 3013,
            "transcript": "user: I need a reservation.",
        }
        api_response.side_effect = [
            {
                "output": [
                    {
                        "type": "function_call",
                        "call_id": "call-1",
                        "name": "get_call_transcript",
                        "arguments": '{"call_id":3013}',
                    }
                ]
            },
            {"output_text": "Sarah asked for a reservation."},
        ]
        message = SimpleNamespace(body="Show me Sarah's transcript")

        answer = answer_owner_message(message)

        self.assertEqual(answer.text, "Sarah asked for a reservation.")
        self.assertEqual(answer.tool_names, ("get_call_transcript",))
        execute_tool.assert_called_once_with(
            message,
            "get_call_transcript",
            {"call_id": 3013},
        )
        self.assertEqual(api_response.call_count, 2)


class DigestRewriteTests(SimpleTestCase):
    @override_settings(OPENAI_API_KEY="test-key")
    @patch("owner_agent.services.digest_rewrite.requests.post")
    @patch("owner_agent.services.digest_rewrite._call_evidence")
    def test_final_editor_receives_transcript_and_preserves_attention_phone(
        self,
        call_evidence,
        post,
    ):
        preview = SimpleNamespace(
            message_body="Hello Dear Owner\n\nDraft message",
            total_calls=1,
            handled_calls=0,
            unhandled_calls=1,
            attention_calls=1,
            context_calls=0,
            location_breakdown=[
                {
                    "location_name": "160 Main",
                    "total_calls": 1,
                    "handled_calls": 0,
                    "unhandled_calls": 1,
                    "attention_calls": 1,
                    "context_calls": 0,
                    "attention_items": [],
                    "context_items": [],
                }
            ],
            attention_items=[
                {
                    "call_id": 3013,
                    "phone_number": "(248) 238-0443",
                }
            ],
            call_assessments=[],
        )
        call_evidence.return_value = {
            "draft_message": preview.message_body,
            "total_calls": 1,
            "handled_calls": 0,
            "unhandled_calls": 1,
            "attention_calls": 1,
            "context_calls": 0,
            "locations": [
                {
                    "location_name": "160 Main",
                    "attention_items": [
                        {
                            "call_id": 3013,
                            "transcript": "user: Private party.",
                        }
                    ],
                    "context_items": [],
                }
            ],
        }
        post.return_value.status_code = 200
        post.return_value.text = ""
        post.return_value.json.return_value = {
            "output_text": '{"message":"Hello Dear Owner\\n\\n160 Main\\n\\nAn unnamed caller (248) 238-0443 asked about a private party."}'
        }

        result = rewrite_digest_message(preview)

        self.assertIn("160 Main", result)
        self.assertIn("(248) 238-0443", result)
        request_payload = post.call_args.kwargs["json"]
        self.assertIn("Private party.", request_payload["input"][1]["content"])
