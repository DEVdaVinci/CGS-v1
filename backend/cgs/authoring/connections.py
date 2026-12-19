"""Local OAuth consent endpoints and connection management."""
from base64 import urlsafe_b64encode
from datetime import timedelta
from hashlib import sha256
from secrets import token_urlsafe
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

from django.conf import settings
from django.db import transaction
from django.http import HttpResponseRedirect
from django.utils import timezone
from django.utils.cache import add_never_cache_headers
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_GET
from rest_framework.response import Response

from cgs.api import CgsError, CgsView, resource_unavailable
from .models import AuthoringConnection, AuthoringConnectionAction, AuthoringConsent, AuthoringInstallation


PLAN_SCOPE = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
AUTHORIZE_URL = "https://auth.openai.com/api/accounts/authorize"


def require_object(data, allowed):
    if not isinstance(data, dict) or set(data) - allowed:
        raise CgsError(400, "INVALID_INPUT", "Check the submitted values.")
    return data


def connection_for(owner, connection_id, *, lock=False):
    query = AuthoringConnection.objects.filter(owner=owner, pk=connection_id)
    if lock:
        query = query.select_for_update()
    connection = query.first()
    if not connection:
        raise resource_unavailable()
    return connection


def connection_public(connection):
    return {"id": str(connection.id), "label": connection.label, "enabled": connection.enabled,
            "plan_enabled": connection.plan_enabled, "spending_confirmed": connection.spending_confirmed,
            "models": connection.catalog}


def action_public(action):
    return {"id": str(action.id), "kind": action.kind, "state": action.state, "error_code": action.error_code}


class ConnectionsView(CgsView):
    def get(self, request):
        now = timezone.now()
        return Response({
            "connections": [connection_public(item) for item in
                            AuthoringConnection.objects.filter(owner=request.user).order_by("label", "id")],
            "actions": [action_public(item) for item in AuthoringConnectionAction.objects.filter(
                owner=request.user, created_at__gte=now - timedelta(minutes=20)).order_by("-created_at")[:8]],
        })


class ConnectView(CgsView):
    def post(self, request):
        data = require_object(request.data, {"connection_id"})
        origin = settings.AUTHORING_LOOPBACK_ORIGIN
        parts = urlsplit(origin)
        if (parts.scheme != "http" or parts.hostname != "127.0.0.1" or parts.username or
                parts.password or parts.path or parts.query or parts.fragment or
                request.get_host() != parts.netloc):
            raise CgsError(400, "LOOPBACK_REQUIRED", "Open CGS at its configured 127.0.0.1 address before connecting.")
        connection = None
        if data.get("connection_id"):
            from cgs.api import parse_id
            connection = connection_for(request.user, parse_id(data["connection_id"], "connection_id"))
        state = token_urlsafe(32)
        verifier = token_urlsafe(64)
        nonce = token_urlsafe(32)
        challenge = urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip("=")
        host, _ = AuthoringInstallation.objects.get_or_create(pk=1)
        redirect = origin + "/auth/callback"
        AuthoringConsent.objects.filter(expires_at__lte=timezone.now()).delete()
        AuthoringConsent.objects.create(state_digest=sha256(state.encode()).hexdigest(), owner=request.user,
                                        connection=connection, session_key=request.session.session_key,
                                        connection_generation=connection.generation if connection else None,
                                        verifier=verifier, nonce=nonce, redirect_uri=redirect,
                                        expires_at=timezone.now() + timedelta(minutes=10))
        params = {"client_id": connection.client_id if connection else "dynamic_agent_client",
                  "ext_agent_host_id": "urn:uuid:" + str(host.host_id), "response_type": "code",
                  "redirect_uri": redirect, "scope": PLAN_SCOPE, "resource": "https://api.openai.com/v1",
                  "state": state, "nonce": nonce, "code_challenge_method": "S256",
                  "code_challenge": challenge}
        if not connection:
            params["agent_name_hint"] = "CGS"
        elif not connection.plan_enabled:
            params["prompt"] = "consent"
        return Response({"url": AUTHORIZE_URL + "?" + urlencode(params)})


def clean_redirect(status):
    response = HttpResponseRedirect("/authoring/?connection=" + status)
    add_never_cache_headers(response)
    response["Referrer-Policy"] = "no-referrer"
    return response


@require_GET
@sensitive_variables()
def authorization_callback(request):
    # Never expose any provider-supplied callback text or render a debug page.
    try:
        if not request.user.is_authenticated or not request.user.is_active:
            return clean_redirect("invalid")
        states = request.GET.getlist("state")
        if len(states) != 1 or not 1 <= len(states[0]) <= 200:
            return clean_redirect("invalid")
        with transaction.atomic():
            consent = AuthoringConsent.objects.select_for_update().filter(
                state_digest=sha256(states[0].encode()).hexdigest(), owner=request.user,
                session_key=request.session.session_key, expires_at__gt=timezone.now()).first()
            if not consent or consent.redirect_uri != "http://" + request.get_host() + request.path:
                return clean_redirect("invalid")
            connection = consent.connection
            captured_generation = consent.connection_generation
            if connection and connection.generation != captured_generation:
                consent.delete()
                return clean_redirect("invalid")
            verifier, nonce, redirect_uri = consent.verifier, consent.nonce, consent.redirect_uri
            consent.delete()
            if request.GET.getlist("error"):
                return clean_redirect("declined")
            codes, clients = request.GET.getlist("code"), request.GET.getlist("client_id")
            if len(codes) != 1 or not 1 <= len(codes[0]) <= 8192 or len(clients) > 1:
                return clean_redirect("invalid")
            client = clients[0] if clients else connection.client_id if connection else ""
            if not client or client == "dynamic_agent_client" or len(client) > 256 or (connection and client != connection.client_id):
                return clean_redirect("invalid")
            AuthoringConnectionAction.objects.create(
                owner=request.user, connection=connection, kind="exchange",
                payload={"client_id": client, "code": codes[0], "verifier": verifier, "nonce": nonce,
                         "redirect_uri": redirect_uri, "connection_generation": str(captured_generation) if connection else None},
                expires_at=timezone.now() + timedelta(minutes=3))
        return clean_redirect("pending")
    except Exception:
        return clean_redirect("invalid")


class ConnectionView(CgsView):
    def post(self, request, connection_id):
        data = require_object(request.data, {"operation", "confirmed"})
        operation = data.get("operation")
        with transaction.atomic():
            connection = connection_for(request.user, connection_id, lock=True)
            if operation == "confirm_usage":
                if data.get("confirmed") is not True or not connection.enabled or not connection.plan_enabled:
                    raise CgsError(409, "PLAN_NOT_READY", "Connect your plan and confirm usage settings first.")
                connection.spending_confirmed = True
                connection.save(update_fields=["spending_confirmed", "updated_at"])
                return Response(connection_public(connection))
            if operation == "disconnect":
                AuthoringConsent.objects.filter(connection=connection).delete()
                connection.enabled = False
                connection.plan_enabled = False
                connection.spending_confirmed = False
                connection.generation = uuid4()
                connection.catalog = []
                connection.save()
            elif operation != "catalog" or not connection.enabled or not connection.plan_enabled:
                raise CgsError(409, "PLAN_NOT_READY", "Connect your plan first.")
            AuthoringConnectionAction.objects.create(
                owner=request.user, connection=connection, kind=operation,
                payload={"connection_generation": str(connection.generation)},
                expires_at=timezone.now() + (timedelta(days=365) if operation == "disconnect" else timedelta(minutes=5)))
            return Response(connection_public(connection), status=202)
