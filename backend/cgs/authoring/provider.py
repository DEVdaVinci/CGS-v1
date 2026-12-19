"""Official local Sign in with ChatGPT transport.

Only the outbound worker imports this module in production. Provider responses
are untrusted data. No model operation can call an authoring or Wiki writer.
"""
import json
import os
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

import jwt
from django.conf import settings


ISSUER = "https://auth.openai.com"
RESOURCE = "https://api.openai.com/v1"
TOKEN_URL = ISSUER + "/api/accounts/oauth/token"
DIRECT_SCOPE = "chatgpt.tokens.use.direct"
SCOPES = "openid profile email offline_access resource.invoke " + DIRECT_SCOPE
MAX_RESPONSE_BYTES = 8 * 1024 * 1024


PLAN_LIMIT_ERRORS = frozenset({"usage_limit", "subscription_sharing_usage_limit_exceeded"})


class ProviderError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def open_request(url, *, form=None, payload=None, token=None, timeout=60):
    headers = {"Accept": "application/json"}
    data = None
    if form is not None:
        data = urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
        headers["Accept"] = "text/event-stream"
    if token:
        headers["Authorization"] = "Bearer " + token
    request = Request(url, data=data, headers=headers)
    try:
        return build_opener(NoRedirect()).open(request, timeout=timeout)
    except HTTPError as exc:
        try:
            error = json.loads(exc.read(65536))
            code = error.get("error")
            if isinstance(code, dict):
                code = code.get("code")
            if isinstance(code, str) and code.startswith("subscription_sharing_"):
                raise ProviderError(code)
            if code in ("invalid_grant", "invalid_refresh_token", "token_expired",
                        "refresh_token_expired", "refresh_token_invalidated", "refresh_token_reused"):
                raise ProviderError("connection_expired")
        except (ValueError, AttributeError):
            pass
        finally:
            exc.close()
        raise ProviderError({401: "connection_expired", 403: "provider_forbidden",
                             429: "usage_limit", 503: "provider_unavailable"}.get(exc.code, "provider_request_failed")) from None
    except (URLError, TimeoutError, OSError):
        raise ProviderError("provider_unavailable") from None


def json_request(url, **kwargs):
    with open_request(url, **kwargs) as response:
        try:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise ProviderError("provider_response_too_large")
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise ValueError
            return value
        except (ValueError, OSError):
            raise ProviderError("invalid_provider_response") from None


def discovery():
    value = json_request(ISSUER + "/.well-known/openid-configuration")
    if value.get("issuer") != ISSUER:
        raise ProviderError("invalid_provider_identity")
    return value


def trusted_auth_url(value):
    from urllib.parse import urlsplit
    try:
        url = urlsplit(value)
    except (TypeError, ValueError):
        raise ProviderError("invalid_provider_identity") from None
    if url.scheme != "https" or url.netloc != "auth.openai.com" or url.fragment:
        raise ProviderError("invalid_provider_identity")
    return value


def verify_identity(id_token, client_id, nonce):
    if not isinstance(id_token, str) or len(id_token) > 32768:
        raise ProviderError("invalid_provider_identity")
    metadata = discovery()
    jwks = json_request(trusted_auth_url(metadata.get("jwks_uri")))
    try:
        header = jwt.get_unverified_header(id_token)
        allowed = {"RS256", "ES256"} & set(metadata["id_token_signing_alg_values_supported"])
        if header.get("alg") not in allowed:
            raise ValueError
        keys = [key for key in jwks["keys"] if key.get("kid") == header.get("kid")]
        if len(keys) != 1:
            raise ValueError
        signing_key = jwt.PyJWK.from_dict(keys[0], algorithm=header["alg"])
        claims = jwt.decode(id_token, signing_key.key, algorithms=list(allowed),
                            audience=client_id, issuer=ISSUER,
                            options={"require": ["exp", "iss", "aud", "sub", "nonce", "iat"]})
        if claims["nonce"] != nonce or not isinstance(claims["sub"], str) or not claims["sub"]:
            raise ValueError
        if isinstance(claims["aud"], list) and len(claims["aud"]) > 1 and claims.get("azp") != client_id:
            raise ValueError
        if claims.get("azp", client_id) != client_id:
            raise ValueError
        return claims
    except (jwt.PyJWTError, KeyError, TypeError, ValueError):
        raise ProviderError("invalid_provider_identity") from None


def token_values(response, previous=None):
    previous = previous or {}
    if response.get("token_type", "").lower() != "bearer":
        raise ProviderError("invalid_provider_response")
    access = response.get("access_token")
    refresh = response.get("refresh_token", previous.get("refresh_token"))
    lifetime = response.get("expires_in")
    scope = response.get("scope", previous.get("scope", ""))
    if not isinstance(access, str) or not access or type(lifetime) is not int or lifetime <= 0 or not isinstance(scope, str):
        raise ProviderError("invalid_provider_response")
    if DIRECT_SCOPE in scope.split() and (not isinstance(refresh, str) or not refresh):
        raise ProviderError("invalid_provider_response")
    return {
        "access_token": access, "refresh_token": refresh,
        "id_token": response.get("id_token", previous.get("id_token")),
        "expires_at": time.time() + lifetime, "scope": scope,
    }


def exchange(action):
    result = json_request(TOKEN_URL, form={
        "grant_type": "authorization_code", "client_id": action["client_id"],
        "code": action["code"], "code_verifier": action["verifier"],
        "redirect_uri": action["redirect_uri"], "resource": RESOURCE,
    })
    credentials = token_values(result)
    identity = verify_identity(credentials.get("id_token"), action["client_id"], action["nonce"])
    return identity, credentials


def credential_path(connection):
    return settings.AUTHORING_CREDENTIAL_ROOT / (str(connection.id) + ".json")


def store_credentials(connection, credentials):
    root = settings.AUTHORING_CREDENTIAL_ROOT
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=root, prefix=".credential-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"client_id": connection.client_id, "subject": connection.subject,
                       "generation": str(connection.generation),
                       "credentials": credentials}, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, credential_path(connection))
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def credentials_for(connection, *, require_plan=True):
    try:
        with credential_path(connection).open(encoding="utf-8") as handle:
            record = json.load(handle)
        if record["client_id"] != connection.client_id or record["subject"] != connection.subject:
            raise ValueError
        if require_plan and record["generation"] != str(connection.generation):
            raise ValueError
        credentials = record["credentials"]
        if require_plan and DIRECT_SCOPE not in credentials["scope"].split():
            raise ProviderError("plan_permission_missing")
        return credentials
    except (ValueError, KeyError, OSError, TypeError):
        raise ProviderError("connection_expired") from None


def access_token(connection):
    """Caller serializes refresh for this registration."""
    if not connection.enabled or not connection.plan_enabled:
        raise ProviderError("plan_permission_missing")
    credentials = credentials_for(connection)
    if credentials["expires_at"] <= time.time() + 30:
        try:
            reply = json_request(TOKEN_URL, form={
                "grant_type": "refresh_token", "client_id": connection.client_id,
                "refresh_token": credentials["refresh_token"], "resource": RESOURCE,
            })
        except ProviderError as error:
            if error.code == "connection_expired":
                credential_path(connection).unlink(missing_ok=True)
            raise
        credentials = token_values(reply, credentials)
        store_credentials(connection, credentials)
        if DIRECT_SCOPE not in credentials["scope"].split():
            raise ProviderError("plan_permission_missing")
    return credentials["access_token"]


def revoke(connection):
    try:
        credentials = credentials_for(connection, require_plan=False)
        if credentials.get("refresh_token"):
            url = trusted_auth_url(discovery().get("revocation_endpoint"))
            with open_request(url, form={"token": credentials["refresh_token"], "token_type_hint": "refresh_token",
                                         "client_id": connection.client_id}):
                pass
    finally:
        try:
            credential_path(connection).unlink(missing_ok=True)
        except OSError:
            raise ProviderError("local_disconnect_failed") from None


def models_for(token):
    reply = json_request(RESOURCE + "/models", token=token)
    result = []
    for entry in reply.get("models", []):
        if (isinstance(entry, dict) and entry.get("visibility") == "list" and
                isinstance(entry.get("slug"), str) and 0 < len(entry["slug"]) <= 150 and
                isinstance(entry.get("display_name"), str)):
            result.append({"id": entry["slug"], "label": entry["display_name"][:150]})
    return result


def events(response):
    lines = []
    size = 0
    while True:
        line = response.readline(MAX_RESPONSE_BYTES + 1)
        if not line:
            return
        size += len(line)
        if size > MAX_RESPONSE_BYTES:
            raise ProviderError("provider_response_too_large")
        if line in (b"\r\n", b"\n"):
            if lines:
                try:
                    yield json.loads(b"\n".join(lines))
                except ValueError:
                    raise ProviderError("invalid_provider_stream") from None
                lines.clear()
        elif line.startswith(b"data:"):
            lines.append(line[5:].strip())


def response_usage(result):
    usage = result.get("usage")
    if not isinstance(usage, dict):
        return {}
    safe_usage = {k: usage[k] for k in ("input_tokens", "output_tokens", "total_tokens")
                  if type(usage.get(k)) is int and usage[k] >= 0}
    for detail_key, token_key, metric_key in (
        ("input_tokens_details", "cached_tokens", "cached_input_tokens"),
        ("output_tokens_details", "reasoning_tokens", "reasoning_tokens"),
    ):
        details = usage.get(detail_key)
        if isinstance(details, dict):
            count = details.get(token_key)
            if type(count) is int and count >= 0:
                safe_usage[metric_key] = count
    return safe_usage


def completed_output(response, heartbeat=None):
    for event in events(response):
        if heartbeat:
            heartbeat()
        if not isinstance(event, dict):
            raise ProviderError("invalid_provider_stream")
        event_type = event.get("type")
        if event_type in ("response.failed", "response.incomplete", "error"):
            info = event.get("response") or event
            error = info.get("error") or info
            code = error.get("code")
            error = ProviderError(code if isinstance(code, str) and code.startswith("subscription_sharing_")
                                  else "incomplete_provider_response")
            error.usage = response_usage(info)
            raise error
        if event_type == "response.completed":
            result = event.get("response", {})
            if result.get("status") != "completed":
                raise ProviderError("incomplete_provider_response")
            text = []
            for item in result.get("output", []):
                if item.get("type") == "message" and item.get("role") == "assistant":
                    for part in item.get("content", []):
                        if part.get("type") == "refusal":
                            error = ProviderError("provider_refused")
                            error.usage = response_usage(result)
                            raise error
                        if part.get("type") == "output_text" and isinstance(part.get("text"), str):
                            text.append(part["text"])
            if not text:
                error = ProviderError("empty_provider_response")
                error.usage = response_usage(result)
                raise error
            return "".join(text), response_usage(result)
    raise ProviderError("interrupted_provider_stream")


def inference_payload(model, instructions, input_text, max_output_tokens=None):
    payload = {"model": model, "input": [
        {"role": "developer", "content": instructions},
        {"role": "user", "content": input_text},
    ], "store": False, "stream": True}
    if max_output_tokens is not None:
        if type(max_output_tokens) is not int or max_output_tokens <= 0:
            raise ValueError("Invalid provider output cap")
        payload["max_output_tokens"] = max_output_tokens
    return payload


def infer(token, model, instructions, input_text, *, heartbeat=None, max_output_tokens=None):
    payload = inference_payload(model, instructions, input_text, max_output_tokens)
    try:
        with open_request(RESOURCE + "/responses", payload=payload, token=token, timeout=120) as response:
            return completed_output(response, heartbeat=heartbeat)
    except (OSError, TimeoutError):
        raise ProviderError("interrupted_provider_stream") from None
