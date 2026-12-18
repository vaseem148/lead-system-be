from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    OWNER, MANAGER = "owner", "manager"
    ROLES = [(OWNER, "Owner"), (MANAGER, "Manager")]

    first_name = last_name = None
    name = models.CharField(max_length=80)
    role = models.CharField(max_length=10, choices=ROLES, default=MANAGER)

    def __str__(self):
        return self.name or self.username

    @property
    def is_owner(self):
        return self.role == self.OWNER
