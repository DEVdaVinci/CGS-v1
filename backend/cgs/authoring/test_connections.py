from hashlib import sha256
from unittest.mock import patch
from urllib.parse import urlsplit, parse_qs
from uuid import uuid4
import time

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from django.contrib.auth import get_user_model
from django.test import TestCase, SimpleTestCase, override_settings
from rest_framework.test import APIClient

from cgs.authoring import provider
from cgs.authoring.models import AuthoringConsent, AuthoringConnection, AuthoringConnectionAction


@override_settings(AUTHORING_LOOPBACK_ORIGIN="http://127.0.0.1:8010")
class OAuthConsentTests(TestCase):
    host = "127.0.0.1:8010"

    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="consent-owner", password="local-fixture")
        self.other = get_user_model().objects.create_user(username="consent-other", password="local-fixture")
        self.browser = APIClient()
        self.browser.force_login(self.owner)

    def connect(self, connection=None):
        response = self.browser.post("/api/v1/authoring/connections/connect",
                                     {"connection_id": str(connection.pk)} if connection else {},
                                     format="json", HTTP_HOST=self.host)
        self.assertEqual(response.status_code, 200, response.data)
        params = parse_qs(urlsplit(response.data["url"]).query)
        self.assertEqual(params["redirect_uri"], ["http://127.0.0.1:8010/auth/callback"])
        self.assertEqual(params["code_challenge_method"], ["S256"])
        return params["state"][0]

    def callback(self, state, **kwargs):
        return self.browser.get("/auth/callback", {"state": state, "code": "synthetic-code",
                                                   "client_id": "oaiapp_syn_123", **kwargs}, HTTP_HOST=self.host)

    def test_state_binds_session_and_is_consumed_once(self):
        state = self.connect()
        second = APIClient()
        second.force_login(self.other)
        response = second.get("/auth/callback", {"state": state, "code": "wrong", "client_id": "oaiapp_syn_123"},
                              HTTP_HOST=self.host)
        self.assertTrue(response.url.endswith("connection=invalid"))
        self.assertFalse(AuthoringConnectionAction.objects.exists())
        response = self.callback(state)
        self.assertTrue(response.url.endswith("connection=pending"))
        self.assertFalse(AuthoringConsent.objects.filter(state_digest=sha256(state.encode()).hexdigest()).exists())
        self.assertEqual(AuthoringConnectionAction.objects.count(), 1)
        self.assertTrue(self.callback(state).url.endswith("connection=invalid"))
        self.assertEqual(AuthoringConnectionAction.objects.count(), 1)
        self.assertEqual(response["Referrer-Policy"], "no-referrer")

    def test_disconnect_revokes_pending_reauthorization(self):
        connection = AuthoringConnection.objects.create(owner=self.owner, client_id="oaiapp_syn_123",
            subject="owner", label="Synthetic", enabled=True, plan_enabled=True)
        state = self.connect(connection)
        disconnect = self.browser.post(f"/api/v1/authoring/connections/{connection.pk}", {"operation": "disconnect"},
                                       format="json", HTTP_HOST=self.host)
        self.assertEqual(disconnect.status_code, 202, disconnect.data)
        self.assertTrue(self.callback(state).url.endswith("connection=invalid"))
        self.assertEqual(list(AuthoringConnectionAction.objects.values_list("kind", flat=True)), ["disconnect"])
        connection.refresh_from_db()
        self.assertFalse(connection.enabled)


class TokenIdentityTests(SimpleTestCase):
    def test_signature_audience_and_nonce_are_independently_verified(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwk = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
        jwk.update({"kid": "test"})
        claims = {"iss": provider.ISSUER, "sub": "synthetic-sub", "aud": "client-id", "nonce": "valid",
                  "iat": int(time.time()), "exp": int(time.time()) + 120}
        token = jwt.encode(claims, key, algorithm="RS256", headers={"kid": "test"})
        with patch.object(provider, "discovery", return_value={"issuer": provider.ISSUER,
                          "jwks_uri": provider.ISSUER + "/.well-known/jwks.json",
                          "id_token_signing_alg_values_supported": ["RS256"]}), \
                patch.object(provider, "json_request", return_value={"keys": [jwk]}):
            self.assertEqual(provider.verify_identity(token, "client-id", "valid")["sub"], "synthetic-sub")
            with self.assertRaisesRegex(provider.ProviderError, "invalid_provider_identity"):
                provider.verify_identity(token, "client-id", "wrong")
            with self.assertRaisesRegex(provider.ProviderError, "invalid_provider_identity"):
                provider.verify_identity(token, "wrong-client", "valid")
