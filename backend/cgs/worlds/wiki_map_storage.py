"""Durable disposal for staging objects removed from the Wiki."""

from datetime import timedelta
import logging

from django.core.files.storage import default_storage
from django.db import transaction
from django.utils import timezone

from .models import WikiMapImage, WikiMapImageDisposal


logger = logging.getLogger(__name__)
DISPOSAL_RETRY = timedelta(minutes=5)


def drain_map_image_disposal(*, storage_keys=None, limit=20):
    due = WikiMapImageDisposal.objects.filter(available_at__lte=timezone.now())
    if storage_keys is not None:
        due = due.filter(storage_key__in=storage_keys)
    for _ in range(limit):
        with transaction.atomic():
            task = due.select_for_update(skip_locked=True).order_by("available_at", "pk").first()
            if task is None:
                break
            # A map always receives a new physical key. Preserve the object if
            # any surviving row refers to it, including older imported rows.
            if not WikiMapImage.objects.filter(storage_key=task.storage_key).exists():
                try:
                    default_storage.delete(task.storage_key)
                except FileNotFoundError:
                    pass
                except OSError:
                    logger.warning("Map staging cleanup will retry.", exc_info=True)
                    task.available_at = timezone.now() + DISPOSAL_RETRY
                    task.save(update_fields=["available_at"])
                    continue
            task.delete()
