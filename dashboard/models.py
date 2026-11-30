"""The admin portal owns no data; this model only anchors its permissions."""

from django.db import models

from dashboard.permissions import PERMISSIONS


class AdminAccess(models.Model):
    class Meta:
        managed = False
        default_permissions = ()
        permissions = list(PERMISSIONS.items())
