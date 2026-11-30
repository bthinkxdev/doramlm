"""
Delhivery is switched off: nothing books, tracks or receives callbacks. The app stays installed only
so its past shipment records remain, visible in the Django admin.
"""

from django.apps import AppConfig


class DelhiveryConfig(AppConfig):
    name = "delhivery"
    default_auto_field = "django.db.models.BigAutoField"
