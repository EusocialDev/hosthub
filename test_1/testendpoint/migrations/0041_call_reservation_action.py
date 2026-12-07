from django.db import migrations, models
import re


def populate_reservation_actions(apps, schema_editor):
    Call = apps.get_model("testendpoint", "Call")
    calls_to_update = []

    for call in Call.objects.filter(display_category="reservation").iterator():
        variables = call.variables if isinstance(call.variables, dict) else {}
        structured_values = [
            variables.get("reservation_action"),
            variables.get("reservation_intent"),
            variables.get("reservation_request_type"),
            variables.get("request_type"),
        ]
        text_values = [
            variables.get("request"),
            variables.get("reservation_request"),
            variables.get("user_message"),
            call.summary,
        ]
        action_text = " ".join(
            str(value).strip()
            for value in structured_values + text_values
            if value not in (None, "")
        ).lower()

        if call.disposition == "reservation_canceled" or re.search(
            r"\bcancel\w*\b", action_text
        ):
            call.reservation_action = "cancel"
            calls_to_update.append(call)

    if calls_to_update:
        Call.objects.bulk_update(calls_to_update, ["reservation_action"])


class Migration(migrations.Migration):
    dependencies = [
        ("testendpoint", "0040_location_ghl_api_token_env_var"),
    ]

    operations = [
        migrations.AddField(
            model_name="call",
            name="reservation_action",
            field=models.CharField(
                blank=True,
                choices=[
                    ("new", "New reservation"),
                    ("update", "Update reservation"),
                    ("cancel", "Cancel reservation"),
                    ("question", "Reservation question"),
                    ("other", "Other reservation request"),
                ],
                db_index=True,
                help_text="The caller's reservation intent, independent of how the call was handled.",
                max_length=20,
                null=True,
            ),
        ),
        migrations.RunPython(populate_reservation_actions, migrations.RunPython.noop),
    ]
