from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("testendpoint", "0042_callsession_provider_callsession_provider_call_id"),
    ]

    operations = [
        migrations.AddField(
            model_name="callsession",
            name="caller_name",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="callsession",
            name="caller_name_lookup_attempted_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="callsession",
            name="caller_name_source",
            field=models.CharField(blank=True, default="", max_length=30),
        ),
    ]
