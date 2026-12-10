from uuid import uuid4

from django.contrib.auth.models import AbstractUser
from django.db import models
from django.contrib.postgres.functions import RandomUUID


class Account(AbstractUser):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    wiki_write_epoch = models.UUIDField(db_default=RandomUUID(), editable=False)
