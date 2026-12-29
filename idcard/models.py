from django.db import models

from accounts.models import PortalUser


class IdCardDetails(models.Model):
    """What a person adds to their own ID card: the photo, and the two details
    HRMS does not hold for us (blood group, emergency number) - plus a
    mobile, used where HRMS has no office number.

    The photo is kept IN the database, resized to a passport-size JPEG
    (~50 KB), not under media/: everything under media/ is served to anyone
    holding the link, and this is a face beside a name and an employee code.
    It only ever leaves through the signed-in owner's own /me/ answer."""
    id = models.AutoField(primary_key=True)
    user = models.OneToOneField(PortalUser, on_delete=models.CASCADE, related_name='id_card')
    photo = models.BinaryField(null=True, blank=True)
    photo_updated_at = models.DateTimeField(null=True, blank=True)
    blood_group = models.CharField(max_length=5, blank=True)
    emergency_mobile = models.CharField(max_length=20, blank=True)
    mobile = models.CharField(max_length=20, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'ID card details: {self.user_id}'
