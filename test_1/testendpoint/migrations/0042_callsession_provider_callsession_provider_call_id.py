from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("testendpoint", "0041_call_reservation_action"),
    ]

    operations = [
        migrations.AddField(
            model_name="callsession",
            name="provider",
            field=models.CharField(
                choices=[("bland", "Bland"), ("retell", "Retell")],
                db_index=True,
                default="bland",
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="callsession",
            name="provider_call_id",
            field=models.CharField(
                blank=True,
                db_index=True,
                help_text="The call identifier used by the provider (for example, Retell's call_id).",
                max_length=255,
                null=True,
            ),
        ),
    ]
