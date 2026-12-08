"""Before the Polish service launches (service.enabled = false), the app must stay in own-key mode."""
import json

import pytest

from wa_core import config, shared_data


@pytest.fixture
def not_launched(monkeypatch):
    monkeypatch.setattr(shared_data, "service_enabled", lambda: False)


def test_shipped_default_is_not_launched():
    # The repo ships with the service off until the operator launches it (see docs/OPERATOR.md).
    assert shared_data.load()["service"]["enabled"] is False


def test_new_install_uses_own_key(not_launched, tmp_path):
    cfg = config.load(tmp_path / "none.json")
    assert cfg.auth_mode == "api_key" and not cfg.uses_account and not cfg.account_available


def test_saved_account_mode_is_ignored_until_launch(not_launched, tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"auth_mode": "account"}))
    assert not config.load(p).uses_account


def test_custom_service_address_still_allows_accounts(not_launched, tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"auth_mode": "account", "server_url": "http://127.0.0.1:8787"}))
    cfg = config.load(p)
    assert cfg.account_available and cfg.uses_account


def test_checks_go_to_anthropic_directly_before_launch(not_launched, monkeypatch, tmp_path):
    from wa_core import analyze as analyze_mod
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"auth_mode": "account", "api_key": "k"}))
    cfg = config.load(p)
    called = {}
    monkeypatch.setattr(analyze_mod, "claude_analyze", lambda text, mode, c: called.setdefault("own_key", True), raising=False)
    monkeypatch.setattr(analyze_mod.claude_client, "analyze", lambda text, mode, c: called.setdefault("own_key", True), raising=False)

    class Boom:
        def analyze(self, *a):
            raise AssertionError("account service used before launch")
    analyze_mod.analyze("hello", "fix", cfg, Boom())
    assert called == {"own_key": True}
