from __future__ import annotations

from types import SimpleNamespace

import pytest
from supabase_auth.errors import AuthApiError

import sentinel_api.auth as auth_module


ACCOUNT = "e8b6a437-cc7d-4423-8dcf-c49d79573df2"


class FakeSupabase:
    def __init__(self, *, user=None, context=None, auth_error=None):
        self.auth = SimpleNamespace(get_user=self.get_user)
        self.context = context
        self.auth_error = auth_error

    def get_user(self, token):
        assert token == "valid-token"
        if self.auth_error:
            raise self.auth_error
        return SimpleNamespace(user=SimpleNamespace(id=ACCOUNT))

    def rpc(self, function, parameters):
        assert function == "get_request_context"
        assert parameters == {"p_account": ACCOUNT}
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=self.context))


def test_supabase_token_verification_loads_role_and_current_consent(monkeypatch):
    client = FakeSupabase(
        context={
            "role": "reviewer",
            "display_name": "Reviewer",
            "consent_current": True,
        }
    )
    monkeypatch.setattr(auth_module, "get_supabase", lambda **_kwargs: client)

    session = auth_module.verify_supabase_access_token("valid-token")

    assert session is not None
    assert session.account_uuid == ACCOUNT
    assert session.role == "reviewer"
    assert session.consent_current is True
    assert "valid-token" not in repr(session)


def test_invalid_supabase_token_is_authentication_failure(monkeypatch):
    client = FakeSupabase(
        auth_error=AuthApiError("Invalid token", status=401, code=None),
    )
    monkeypatch.setattr(auth_module, "get_supabase", lambda **_kwargs: client)

    assert auth_module.verify_supabase_access_token("valid-token") is None


def test_authentication_configuration_error_is_explicit(monkeypatch):
    def missing_config(**_kwargs):
        raise ValueError("private setup detail")

    monkeypatch.setattr(auth_module, "get_supabase", missing_config)

    with pytest.raises(auth_module.SessionAuthenticationNotConfigured):
        auth_module.verify_supabase_access_token("valid-token")
