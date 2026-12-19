"""Outbound connection work. The API never reads provider credentials."""
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from . import provider
from .models import AuthoringConnection, AuthoringConnectionAction, AuthoringConsent


def claim_action():
    now = timezone.now()
    with transaction.atomic():
        AuthoringConsent.objects.filter(expires_at__lte=now).delete()
        AuthoringConnectionAction.objects.filter(state__in=["queued", "running"], expires_at__lte=now).exclude(kind="disconnect", state="queued").update(
            state="failed", error_code="connection_attempt_expired", payload={})
        action = AuthoringConnectionAction.objects.select_for_update(skip_locked=True).filter(
            state="queued", expires_at__gt=now).order_by("created_at").first()
        if not action:
            return None
        action.state = "running"
        if action.kind == "disconnect":
            from datetime import timedelta
            action.expires_at = now + timedelta(minutes=5)
        action.save(update_fields=["state", "expires_at"])
        return action.pk


def process_action(action_id):
    try:
        with transaction.atomic():
            action = AuthoringConnectionAction.objects.select_for_update().get(pk=action_id)
            if action.state != "running" or action.expires_at <= timezone.now():
                return
            owner = get_user_model().objects.filter(id=action.owner_id, is_active=True).first()
            if not owner and action.kind != "disconnect":
                raise provider.ProviderError("account_unavailable")
            connection = None
            if action.connection_id:
                connection = AuthoringConnection.objects.select_for_update().get(pk=action.connection_id, owner_id=action.owner_id)
                if str(connection.generation) != action.payload["connection_generation"]:
                    raise provider.ProviderError("connection_changed")
            if action.kind == "exchange":
                identity, credentials = provider.exchange(action.payload)
                if connection and identity["sub"] != connection.subject:
                    raise provider.ProviderError("connection_identity_changed")
                if not get_user_model().objects.filter(id=action.owner_id, is_active=True).exists() or action.expires_at <= timezone.now():
                    raise provider.ProviderError("account_unavailable")
                if not connection:
                    if AuthoringConnection.objects.filter(client_id=action.payload["client_id"]).exists():
                        raise provider.ProviderError("connection_registration_exists")
                    connection = AuthoringConnection(owner_id=action.owner_id, client_id=action.payload["client_id"],
                                                     subject=identity["sub"])
                connection.label = str(identity.get("email") or identity.get("name") or "ChatGPT account")[:256]
                connection.generation = uuid4()
                connection.enabled = True
                connection.plan_enabled = provider.DIRECT_SCOPE in credentials["scope"].split()
                connection.spending_confirmed = False
                connection.catalog = []
                provider.store_credentials(connection, credentials)
                connection.save()
                action.connection = connection
            elif action.kind == "catalog":
                connection.catalog = provider.models_for(provider.access_token(connection))
                connection.save(update_fields=["catalog", "updated_at"])
            elif action.kind == "disconnect":
                provider.revoke(connection)
            else:
                raise provider.ProviderError("invalid_connection_action")
            action.state = "complete"
            action.payload = {}
            action.save(update_fields=["state", "payload", "connection"])
    except provider.ProviderError as error:
        if error.code in ("connection_expired", "plan_permission_missing"):
            action = AuthoringConnectionAction.objects.filter(pk=action_id).first()
            if action and action.connection_id and action.payload.get("connection_generation"):
                AuthoringConnection.objects.filter(pk=action.connection_id, generation=action.payload["connection_generation"]).update(
                    enabled=False, plan_enabled=False, spending_confirmed=False, catalog=[], generation=uuid4())
        AuthoringConnectionAction.objects.filter(pk=action_id, state="running").update(
            state="failed", error_code=error.code, payload={})
    except Exception:
        # Secret-bearing callback values and raw remote bodies never enter logs.
        AuthoringConnectionAction.objects.filter(pk=action_id, state="running").update(
            state="failed", error_code="connection_action_failed", payload={})
