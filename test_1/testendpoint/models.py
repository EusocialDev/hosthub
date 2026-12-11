from django.db import models
from django.utils import timezone
from django.contrib.postgres.fields import ArrayField
from django.contrib.auth.hashers import make_password, check_password
from django.core.exceptions import ValidationError
from django.conf import settings



# Disposition (how the call was handled) choices
DISPOSITION_CHOICES = [
    ("reservation_placed", "Reservation Placed by Host"),
    ("reservation_confirmed", "Reservation Confirmed with Caller"),
    ("reservation_link", "Reservation Placed via Link Sent to Caller"),
    ("reservation_update", "Reservation Successfully Updated by Host"),
    ("reservation_canceled", "Reservation Canceled by Host"),

    ("carryout_ai_host", "Carryout Order Placed via AI Host"),
    ("carryout_link", "Carryout Order Placed via Link Sent to Caller"),

    ("message_handled", "Message Left by Caller Handled by Host"),

    ("questions_answered", "Caller Had Questions That Were Answered by AI Host"),

    ("private_party", "Informed Manager About Private Party First Inquiry"),
    ("private_party_message", "Informed Manager About Message Left About Existing Private Party"),

    ("other", "Other"),
]

# Reservation intent is separate from disposition: it describes what the
# caller wanted, even before a host handles the call.
RESERVATION_ACTION_CHOICES = [
    ("new", "New reservation"),
    ("update", "Update reservation"),
    ("cancel", "Cancel reservation"),
    ("question", "Reservation question"),
    ("other", "Other reservation request"),
]

WEEKDAY_CHOICES = [
    (0, "Monday"),
    (1, "Tuesday"),
    (2, "Wednesday"),
    (3, "Thursday"),
    (4, "Friday"),
    (5, "Saturday"),
    (6, "Sunday"),
]

TIME_ZONE_CHOICES = [
    ("UTC", "UTC"),
    ("America/Detroit", "America/Detroit"),
    ("America/Chicago", "America/Chicago"),
    ("America/Denver", "America/Denver"),
    ("America/Los_Angeles", "America/Los_Angeles"),
    ("Pacific/Honolulu", "Pacific/Honolulu"),
]

class Call(models.Model):
    # Tenant Info
    account = models.ForeignKey(
        "Account",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="calls",
    )
    location = models.ForeignKey(
        "Location",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="calls",
    )
    phone_number = models.ForeignKey(
        "PhoneNumber",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="calls",
    )

    # ID
    bland_call_id = models.CharField(max_length=250, unique=True)

    # Phone Info
    from_number = models.CharField(max_length=50, null=True, blank=True)
    to_number = models.CharField(max_length=50, null=True, blank=True)

    # User name
    user_name = models.CharField(max_length=50, null=True, blank=True)

    # Time Stamps
    created_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null= True, blank=True)

    # Duration 
    duration_seconds = models.IntegerField(null=True, blank=True)

    # Status
    queue_status = models.CharField(max_length=50, null=True, blank=True)
    bland_status = models.CharField(max_length=50, null=True, blank=True)
    completed = models.BooleanField(default=False)

    # Content
    summary = models.TextField(null=True, blank=True)
    full_transcript = models.TextField(null=True, blank=True)
    transcripts = models.JSONField(null=True, blank=True)

    pathway_tags = ArrayField(
        base_field=models.CharField(max_length=255),
        default=list,
        blank= True,
        null=True
    )

    variables = models.JSONField(null=True, blank=True)
    metadata = models.JSONField(null=True, blank=True)

    # HostHub Categories
    display_category = models.CharField(
        max_length=50,
        default="other",
        choices=[
            ("reservation", "Reservation"),
            ("carryout", "Carryout"),
            ("leave_message", "Leave a message"),
            ("other", "Other"),
            ("private_events", "Private Events"),
        ]
    )

    reservation_action = models.CharField(
        max_length=20,
        choices=RESERVATION_ACTION_CHOICES,
        null=True,
        blank=True,
        db_index=True,
        help_text="The caller's reservation intent, independent of how the call was handled.",
    )

    #Ingestion status
    ingested_at = models.DateTimeField(null=True, blank=True)

    # HostHub Host actions 
    host_status = models.CharField(
        max_length=50,
        default="needs_action",
        choices=[
            ("needs_action", "Needs Action"),
            ("resolved", "Resloved"),
        ]
    )


    notes = models.TextField(null=True, blank=True)    
    
    # Handled info
    handled_at = models.DateTimeField(null=True, blank=True)
    handled_by = models.CharField(max_length=20, choices=[
        ("david", "David"),
        ("derek", "Derek"),
        ('gabriel', "Gabriel"),
        ('brian','Brian'),
        ('miguel', 'Miguel'),
        ('adiana', 'Adriana')
    ], null=True, blank=True)

    handled_by_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="handled_calls",
    )
    disposition = models.CharField(max_length=50, choices=DISPOSITION_CHOICES, null=True, blank=True)

    recovery_sms_sent_at = models.DateTimeField(null=True, blank=True, help_text="When a carryout cart recovery SMS was sent to the caller")




    def mark_resolved(self, handled_by_user=None, disposition=None):
        self.host_status = "resolved"
        self.handled_at = timezone.now()
        if handled_by_user:
            self.handled_by_user = handled_by_user
        if disposition:
            self.disposition = disposition
        
        self.save()

    def get_handled_by_display(self):
        if not self.handled_by_user:
            return ""

        return (
            self.handled_by_user.first_name
            or self.handled_by_user.get_full_name()
            or self.handled_by_user.username
        )

    def __str__(self):
        return f"Call from {self.user_name} phone number: {self.from_number} about: ({self.display_category})"

class CallSession(models.Model):
    class Provider(models.TextChoices):
        BLAND = "bland", "Bland"
        RETELL = "retell", "Retell"

    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        ACTIVE = "active", "Active"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"
        TRANSFERRED = "transferred", "Transferred"
        ABANDONED = "abandoned", "Abandoned"

    call_id = models.CharField(max_length=250, unique=True)
    provider = models.CharField(
        max_length=20,
        choices=Provider.choices,
        default=Provider.BLAND,
        db_index=True,
    )
    provider_call_id = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        db_index=True,
        help_text="The call identifier used by the provider (for example, Retell's call_id).",
    )
    caller_name = models.CharField(max_length=255, blank=True, default="")
    caller_name_source = models.CharField(max_length=30, blank=True, default="")
    caller_name_lookup_attempted_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.QUEUED,
        db_index=True,
    )

    from_number=models.CharField(
        max_length=30,
        null=True,
        blank=True,
        db_index=True,
        help_text="Caller phone number (from Bland 'from' field)"

    )

    to_number = models.CharField(max_length=30, null=True, blank=True, db_index=True, help_text="Receiver phone number (from Bland 'to' field)")

    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)

    last_event_at = models.DateTimeField(null=True, blank=True, db_index=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["status", "updated_at"]),
        ]

class TranscriptTurn(models.Model):
    class Role(models.TextChoices):
        AGENT = "agent", "Agent"
        USER = "user", "User"
    
    call = models.ForeignKey(
        CallSession,
        on_delete=models.CASCADE,
        related_name="transcript_turns",
        db_index=True,
    )
    
    role = models.CharField(
        max_length=20,
        choices=Role.choices,
        db_index=True,
    )

    text = models.TextField(blank=True, null=True)

    sequence = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    dedupe_hash = models.CharField(max_length=64, blank=True, null=True, db_index=True)

    class Meta:
        ordering = ["sequence"]
        indexes = [
            models.Index(fields=["call", "created_at"]),
        ]
        constraints = [
            models.UniqueConstraint(fields=["call", "sequence"], name="unique_seq_per_call", condition=models.Q(sequence__isnull=False))
        ]

class CallAlert(models.Model):
    class Severity(models.TextChoices):
        YELLOW = "yellow", "Yellow"
        RED = "red", "Red"

    call = models.ForeignKey(
        CallSession,
        on_delete=models.CASCADE,
        related_name='alerts',
        db_index=True,
    )
    severity = models.CharField(
        max_length=20,
        choices=Severity.choices,
        db_index=True,
    )
    reason_code = models.CharField(max_length=80, blank=True, null=True)
    message = models.TextField(blank=True, null=True)

    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["resolved_at", "severity", "-created_at"]),
            models.Index(fields=["call", "resolved_at"]),
        ]



# ------------------------
# MULTI-TENANT MODELS
# ------------------------

class Account(models.Model):
    name = models.CharField(max_length=255)
    slug = models.SlugField(max_length=255, unique=True)
    is_active = models.BooleanField(default=True)
    login_username = models.CharField(max_length=255, unique=True, blank=True, null=True)
    login_password_hash = models.CharField(max_length=128, blank=True, null=True)

    #For future integration with Eusocial
    external_platform_id = models.CharField(max_length=255, blank=True, null=True)
    daily_report_email = models.EmailField(verbose_name="Report Email", blank=True, null=True)
    daily_report_email_enabled = models.BooleanField(default=False)
    # timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name
    
    def set_login_password(self, raw_password):
        if not raw_password or len(raw_password) < 6:
            raise ValueError("Password must be at least 6 characters.")
        self.login_password_hash = make_password(raw_password)

    def check_login_password(self, raw_password):
        if not self.login_password_hash:
            return False
        return check_password(raw_password, self.login_password_hash)

class Location(models.Model):
    STATUS_CHOICES = [
        ("open", "Open"),
        ("closed", "Closed"),
    ]

    account = models.ForeignKey(
        "Account",
        on_delete=models.CASCADE,
        related_name="locations",
    )
    name = models.CharField(max_length=255)
    logo = models.ImageField(upload_to="location_logos/", blank=True, null=True)
    is_active = models.BooleanField(default=True)
    slug = models.SlugField(max_length=255, unique=True, blank=True, null=True)
    ghl_location_id = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        db_index=True,
        verbose_name="GoHighLevel Location ID",
        help_text="The GoHighLevel sub-account/location ID used by the owner agent.",
    )
    ghl_api_token_env_var = models.CharField(
        max_length=100,
        blank=True,
        default="",
        verbose_name="GoHighLevel Token Environment Variable",
        help_text="Environment variable containing this location's GHL token; do not store the token here.",
    )

    transfer_number = models.CharField(max_length=255, blank=True, null=True, verbose_name="Transfer Phone Number")
    transfer_target = models.CharField(
    max_length=255,
    blank=True,
    null=True,
    verbose_name="OnSip Target",
)

    # Configuration
    timezone = models.CharField(max_length=50, default="UTC", choices=TIME_ZONE_CHOICES)
    scheduling_enabled = models.BooleanField(default=False)
    bland_pathway_id_open = models.CharField(max_length=255, blank=True, null=True)
    bland_pathway_id_closed = models.CharField(max_length=255, blank=True, null=True)

    # Computed desired state
    expected_status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        blank=True,
        null=True,
    )
    expected_pathway_id = models.CharField(max_length=255, blank=True, null=True)
    next_transition_at = models.DateTimeField(blank=True, null=True)
    last_schedule_evaluated_at = models.DateTimeField(blank=True, null=True)
    last_schedule_error = models.TextField(blank=True, null=True)

    # Last successfully applied state in Bland
    last_synced_status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        blank=True,
        null=True,
    )
    last_synced_pathway_id = models.CharField(max_length=255, blank=True, null=True)
    last_pathway_synced_at = models.DateTimeField(blank=True, null=True)
    last_sync_error = models.TextField(blank=True, null=True)

    # Manual override
    manual_override_status = models.CharField(
        max_length=10,
        choices=STATUS_CHOICES,
        blank=True,
        null=True,
    )
    manual_override_until = models.DateTimeField(blank=True, null=True)
    manual_override_reason = models.CharField(max_length=255, blank=True, null=True)
    manual_override_set_at = models.DateTimeField(blank=True, null=True)
    manual_override_set_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="manual_overrides",
        blank=True,
        null=True,
    )

    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.account.name} - {self.name}"
    
    @property
    def is_store_open(self):
        return self.last_synced_pathway_id == self.bland_pathway_id_open

class UserAccess(models.Model):
    ROLE_CHOICES = [
        ("owner", "Owner"),
        ("manager", "Manager"),
        ("host", "Host"),
    ]
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="hosthub_access",
    )

    account = models.ForeignKey(
        Account,
        on_delete=models.CASCADE,
        related_name="user_accesses",
    )

    locations = models.ManyToManyField(
        Location,
        related_name="authorized_users",
        blank=True,
    )

    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default="host")

    pin_hash = models.CharField(max_length=128, blank=True, null=True)

    def set_pin(self, raw_pin):
        if not raw_pin or not raw_pin.isdigit() or len(raw_pin) != 4:
            raise ValueError("PIN must be a 4-digit numeric string.")
        self.pin_hash = make_password(raw_pin)
    
    def check_pin(self, raw_pin):
        if not self.pin_hash:
            return False
        return check_password(raw_pin, self.pin_hash)

    is_active = models.BooleanField(default=True)

    # timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def clean(self):
        super().clean()
        if not self.pk:
            return

        for location in self.locations.all():
            if location.account_id != self.account_id:
                raise ValidationError("All assigned locations must belong to the same account.")

    def __str__(self):
        return f"{self.user.username} -> {self.account.name} ({self.role})"

class PhoneNumber(models.Model):
    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name='phone_numbers')
    location = models.ForeignKey(Location, on_delete=models.CASCADE, related_name='phone_numbers')
    number = models.CharField(max_length=20, unique=True, db_index=True)
    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def clean(self):
        if self.location and self.account and self.location.account_id != self.account_id:
            raise ValidationError("Location must belong to the same account as the phone number.")
            
    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.number} -> {self.location.name} ({self.account.name})"


class RetellPhoneConfiguration(models.Model):
    """Per-phone configuration returned by Retell's inbound webhook."""

    phone_number = models.OneToOneField(
        PhoneNumber,
        on_delete=models.CASCADE,
        related_name="retell_configuration",
    )
    location_description = models.TextField(blank=True)
    location_address = models.TextField(blank=True)
    corking_fee = models.CharField(max_length=100, blank=True)
    private_events_description = models.TextField(blank=True)
    resy_venue_id = models.CharField(max_length=255, blank=True)
    resy_location_slug = models.CharField(max_length=255, blank=True)
    host_email = models.EmailField(blank=True)
    manager_email = models.EmailField(blank=True)
    carryout_api_key = models.CharField(max_length=255, blank=True)
    agent_carryout = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Retell config: {self.phone_number.number}"
    
class BusinessHour(models.Model):
    location = models.ForeignKey(Location, on_delete=models.CASCADE, related_name='business_hours')
    day_of_week = models.IntegerField(choices=WEEKDAY_CHOICES)
    open_time = models.TimeField()
    close_time = models.TimeField()
    is_closed = models.BooleanField(default=False)

    class Meta:
        unique_together = ('location', 'day_of_week')
        indexes = [
            models.Index(fields=['location', 'day_of_week']),
        ]

    def __str__(self):
        if self.is_closed:
            return f"{self.location.name} - {self.get_day_of_week_display()}: Closed"

        return (
            f"{self.location.name} - "
            f"{self.get_day_of_week_display()}: "
            f"{self.open_time} to {self.close_time}"
            )


class DateOverride(models.Model):
    location = models.ForeignKey(
        Location,
        on_delete=models.CASCADE,
        related_name="date_overrides",
    )
    name = models.CharField(max_length=255)
    start_date = models.DateField()
    end_date = models.DateField()
    is_closed = models.BooleanField(default=True)
    open_time = models.TimeField(null=True, blank=True)
    close_time = models.TimeField(null=True, blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="date_overrides",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["start_date"]
        indexes = [
            models.Index(fields=["location", "start_date", "end_date"]),
        ]

    def clean(self):
        super().clean()
        if self.end_date and self.start_date and self.end_date < self.start_date:
            raise ValidationError("end_date cannot be before start_date.")
        if not self.is_closed:
            if not self.open_time or not self.close_time:
                raise ValidationError("open_time and close_time are required for special hours overrides.")

    def __str__(self):
        if self.is_closed:
            return f"{self.location.name} - {self.name} ({self.start_date} to {self.end_date}): Closed"
        return (
            f"{self.location.name} - {self.name} "
            f"({self.start_date} to {self.end_date}): "
            f"{self.open_time} to {self.close_time}"
        )


