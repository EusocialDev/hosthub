from django.contrib import admin
from .models import (
    Call,
    Account,
    Location,
    PhoneNumber,
    RetellPhoneConfiguration,
    UserAccess,
    BusinessHour,
)
from .forms import UserAccessAdminForm
from django import forms


@admin.register(Location)
class LocationAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "account",
        "ghl_location_id",
        "ghl_api_token_env_var",
        "is_active",
    )
    search_fields = (
        "name",
        "slug",
        "account__name",
        "ghl_location_id",
        "ghl_api_token_env_var",
    )
    list_filter = ("account", "is_active")

admin.site.register(PhoneNumber)
admin.site.register(Call)


@admin.register(RetellPhoneConfiguration)
class RetellPhoneConfigurationAdmin(admin.ModelAdmin):
    list_display = (
        "phone_number",
        "get_location",
        "host_email",
        "manager_email",
        "updated_at",
    )
    search_fields = (
        "phone_number__number",
        "phone_number__location__name",
        "phone_number__location__slug",
        "resy_location_slug",
    )
    list_select_related = ("phone_number", "phone_number__location")

    @admin.display(description="Location")
    def get_location(self, obj):
        return obj.phone_number.location.name

class AccountAdminForm(forms.ModelForm):
    login_password = forms.CharField(
        required=False,
        widget=forms.PasswordInput(render_value=False),
        label="Account Login Password",
        help_text="Enter a new account login password. Leave blank to keep the current password.",
    )

    class Meta:
        model = Account
        fields = "__all__"

    def save(self, commit=True):
        account = super().save(commit=False)
        raw_password = self.cleaned_data.get("login_password")

        if raw_password:
            account.set_login_password(raw_password)

        if commit:
            account.save()
            self.save_m2m()

        return account


@admin.register(Account)
class AccountAdmin(admin.ModelAdmin):
    form = AccountAdminForm

    list_display = (
        "name",
        "slug",
        "is_active",
        "login_username",
        "daily_report_email_enabled",
        "daily_report_email",
    )

    search_fields = (
        "name",
        "slug",
        "login_username",
        "daily_report_email",
    )

    list_filter = (
        "is_active",
        "daily_report_email_enabled",
    )

    readonly_fields = (
        "login_password_hash",
    )


@admin.register(UserAccess)
class UserAccessAdmin(admin.ModelAdmin):
    form = UserAccessAdminForm

    fields = ("user", "account", "role", "locations", "pin", "confirm_pin", "is_active")

    readonly_fields = ()


    list_display = ("user", "account", "role", "is_active", "created_at")
    list_filter = ("account", "role", "is_active")
    filter_horizontal = ("locations",)

@admin.register(BusinessHour)
class BusinessHourAdmin(admin.ModelAdmin):
    list_display = ("location", "day_of_week", "open_time", "close_time")

