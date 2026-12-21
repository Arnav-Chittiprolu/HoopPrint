"""Token checks should be local; Supabase Auth is only a fallback."""

from __future__ import annotations

import time
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from jwt import PyJWKClientConnectionError

from app import auth
from app.config import Settings

SUPABASE_URL = "https://example.supabase.co"
ISSUER = f"{SUPABASE_URL}/auth/v1"
HS_SECRET = "legacy-secret-for-tests-only-0123456789"


def _settings(**overrides) -> Settings:
    values = {
        "supabase_url": SUPABASE_URL,
        "supabase_anon_key": "anon",
        "supabase_jwt_secret": HS_SECRET,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def _claims(**overrides) -> dict:
    now = int(time.time())
    claims = {
        "sub": "user-123",
        "email": "player@example.com",
        "aud": "authenticated",
        "iss": ISSUER,
        "iat": now,
        "exp": now + 3600,
    }
    claims.update(overrides)
    return claims


@pytest.fixture
def signing_key():
    return ec.generate_private_key(ec.SECP256R1())


@pytest.fixture
def network_calls(monkeypatch):
    """Record Supabase Auth calls; by default the network says the token is valid."""
    calls: list[str] = []
    state = {"result": {"sub": "user-from-network", "email": None}}

    def fake_verify(token, settings):
        calls.append(token)
        if isinstance(state["result"], Exception):
            raise state["result"]
        return state["result"]

    monkeypatch.setattr(auth, "_verify_with_supabase_auth", fake_verify)
    return SimpleNamespace(calls=calls, state=state)


@pytest.fixture
def jwks(monkeypatch, signing_key):
    """Serve the test key as the project's JWKS; set `.error` to simulate an outage."""
    holder = SimpleNamespace(error=None)

    class FakeJwksClient:
        def get_signing_key_from_jwt(self, token):
            if holder.error:
                raise holder.error
            return SimpleNamespace(key=signing_key.public_key())

    monkeypatch.setattr(auth, "_jwks_client", lambda url: FakeJwksClient())
    return holder


def _es256(signing_key, **claims) -> str:
    return jwt.encode(_claims(**claims), signing_key, algorithm="ES256", headers={"kid": "k1"})


def _current_user(token: str, settings: Settings | None = None):
    creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
    return auth.get_current_user(credentials=creds, settings=settings or _settings())


def test_valid_es256_token_is_checked_locally(jwks, network_calls, signing_key):
    user = _current_user(_es256(signing_key))
    assert user.id == "user-123"
    assert user.email == "player@example.com"
    assert network_calls.calls == []


def test_expired_token_is_rejected_without_network(jwks, network_calls, signing_key):
    token = _es256(signing_key, exp=int(time.time()) - 10)
    with pytest.raises(HTTPException) as exc:
        _current_user(token)
    assert exc.value.status_code == 401
    assert network_calls.calls == []


def test_token_signed_by_another_key_is_rejected(jwks, network_calls):
    forged = _es256(ec.generate_private_key(ec.SECP256R1()))
    network_calls.state["result"] = jwt.InvalidTokenError("Supabase rejected token (403)")
    with pytest.raises(HTTPException) as exc:
        _current_user(forged)
    assert exc.value.status_code == 401


def test_wrong_audience_is_rejected(jwks, network_calls, signing_key):
    network_calls.state["result"] = jwt.InvalidTokenError("Supabase rejected token (403)")
    with pytest.raises(HTTPException):
        _current_user(_es256(signing_key, aud="anon"))


def test_falls_back_to_supabase_when_keys_unreachable(jwks, network_calls, signing_key):
    jwks.error = PyJWKClientConnectionError("jwks down")
    user = _current_user(_es256(signing_key))
    assert user.id == "user-from-network"
    assert len(network_calls.calls) == 1


def test_legacy_hs256_token_is_checked_locally(network_calls):
    token = jwt.encode(_claims(), HS_SECRET, algorithm="HS256")
    user = _current_user(token)
    assert user.id == "user-123"
    assert network_calls.calls == []


def test_hs256_token_with_wrong_secret_is_rejected(network_calls):
    network_calls.state["result"] = jwt.InvalidTokenError("Supabase rejected token (403)")
    token = jwt.encode(_claims(), "some-other-secret-0123456789abcdef", algorithm="HS256")
    with pytest.raises(HTTPException):
        _current_user(token)


def test_malformed_token_is_rejected_without_network(network_calls):
    with pytest.raises(HTTPException) as exc:
        _current_user("not-a-jwt")
    assert exc.value.status_code == 401
    assert network_calls.calls == []


def test_missing_bearer_token_is_rejected():
    with pytest.raises(HTTPException) as exc:
        auth.get_current_user(credentials=None, settings=_settings())
    assert exc.value.status_code == 401
