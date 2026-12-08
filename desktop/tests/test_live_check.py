"""live_check over both paths: the Polish service (/v1/check) and the user's own key (SDK)."""
import json
from types import SimpleNamespace

import anthropic
import httpx2 as httpx
import pytest

from fakes import FakeTokenStore
from test_account_client import BASE, REFRESH, bundle, error, make
from test_claude_client import _status_error, fake_client
from wa_core import claude_client, live, shared_data
from wa_core.account_client import AccountClient
from wa_core.config import Config
from wa_core.errors import (ApiAuth, ApiNetwork, ApiRateLimit, NoApiKey, NoCredits, ServerUnreachable,
                            SignedOut)

CHECK = ("POST", "/v1/check")
BLOCKS = [{"id": 1, "text": "I wnat to go home."}, {"id": 2, "text": "Its fine, thanks a lot."}]
ISSUES = [{"block": 1, "before": "I ", "original": "wnat", "replacement": "want", "type": "spelling",
           "explanation": "Typo."},
          {"block": 2, "before": "", "original": "Its", "replacement": "It's", "type": "grammar",
           "explanation": "Contraction of it is."}]


def check_ok(issues=ISSUES, balance=455):
    return httpx.Response(200, json={"result": {"issues": issues}, "model": "claude-haiku-5-5",
                                     "usage": {"milli_charged": 120, "live_milli": 880, "balance_credits": balance}})


# ---- account ---------------------------------------------------------------

def test_account_live_check_body_and_result():
    client, srv, _ = make({REFRESH: httpx.Response(200, json=bundle(refresh=None)), CHECK: check_ok()})
    client.last_usage = {"balance_credits": 460, "approx_checks_left": 115}
    got = client.live_check(BLOCKS, Config(explanation_language="he", live_style=False))
    assert got == ISSUES
    method, path, body, auth = srv.calls[-1]
    assert (method, path, auth) == ("POST", "/v1/check", "Bearer acc1")
    assert body == {"blocks": BLOCKS, "explanation_language": "he", "style": False}
    assert client.last_usage["balance_credits"] == 455


def test_account_live_check_drops_invalid_issues():
    bad = [{**ISSUES[0], "type": "weird"}, ISSUES[1]]
    client, _, _ = make({REFRESH: httpx.Response(200, json=bundle(refresh=None)), CHECK: check_ok(bad)})
    assert client.live_check(BLOCKS, Config()) == [ISSUES[1]]


def test_account_live_check_refreshes_once_on_401():
    client, srv, _ = make({
        REFRESH: [httpx.Response(200, json=bundle("old", None)), httpx.Response(200, json=bundle("new", None))],
        CHECK: [error(401, "unauthorized"), check_ok()],
    })
    assert client.live_check(BLOCKS, Config()) == ISSUES
    assert [c[3] for c in srv.calls if c[1] == "/v1/check"] == ["Bearer old", "Bearer new"]


def test_account_live_check_402_is_no_credits():
    client, _, _ = make({REFRESH: httpx.Response(200, json=bundle(refresh=None)),
                         CHECK: error(402, "insufficient_credits", buy_url="https://buy", balance=0)})
    with pytest.raises(NoCredits) as ei:
        client.live_check(BLOCKS, Config())
    assert ei.value.buy_url == "https://buy"


def test_account_live_check_signed_out_and_unreachable():
    client, _, _ = make({}, token=None)
    with pytest.raises(SignedOut):
        client.live_check(BLOCKS, Config())

    def boom(request):
        raise httpx.ConnectError("down", request=request)
    client = AccountClient(BASE, FakeTokenStore("r"), http=httpx.Client(transport=httpx.MockTransport(boom)))
    with pytest.raises(ServerUnreachable):
        client.live_check(BLOCKS, Config())


def test_account_live_check_bad_result_shape():
    from wa_core.errors import BadResponse
    client, _, _ = make({REFRESH: httpx.Response(200, json=bundle(refresh=None)),
                         CHECK: httpx.Response(200, json={"result": "nope"})})
    with pytest.raises(BadResponse):
        client.live_check(BLOCKS, Config())


def test_check_blocks_dispatch(monkeypatch):
    seen = []
    monkeypatch.setattr(claude_client, "live_check", lambda b, c: seen.append("own") or [])
    acct = SimpleNamespace(live_check=lambda b, c: seen.append("account") or [])
    live.check_blocks(BLOCKS, Config(auth_mode="api_key", api_key="k"), acct)
    live.check_blocks(BLOCKS, Config(auth_mode="account"), acct)
    assert seen == ["own", "account"]
    with pytest.raises(SignedOut):
        live.check_blocks(BLOCKS, Config(auth_mode="account"), None)
    assert live.check_blocks([], Config(auth_mode="account"), None) == []


# ---- own key ---------------------------------------------------------------

def test_own_key_live_check_request_and_parse():
    c = fake_client(json.dumps({"issues": ISSUES}))
    got = claude_client.live_check(BLOCKS, Config(api_key="k", auth_mode="api_key"), client=c)
    assert got == ISSUES
    kw = c.calls[0]
    assert kw["model"] == "claude-haiku-5-5" and kw["thinking"] == {"type": "disabled"}
    assert kw["max_tokens"] == 2000 and kw["output_config"]["format"]["schema"] == shared_data.live()["schema"]
    assert "fallbacks" not in kw and "betas" not in kw and "temperature" not in kw


def test_own_key_live_check_bad_json_and_refusal_give_empty():
    assert claude_client.live_check(BLOCKS, Config(api_key="k"), client=fake_client("not json")) == []
    assert claude_client.live_check(BLOCKS, Config(api_key="k"), client=fake_client("{}", stop_reason="refusal")) == []


def test_own_key_live_check_errors():
    with pytest.raises(NoApiKey):
        claude_client.live_check(BLOCKS, Config(api_key=""), client=fake_client())
    cases = [(_status_error(anthropic.AuthenticationError, 401), ApiAuth),
             (_status_error(anthropic.RateLimitError, 429), ApiRateLimit),
             (_status_error(anthropic.InternalServerError, 500), ApiNetwork)]
    for exc, expected in cases:
        with pytest.raises(expected):
            claude_client.live_check(BLOCKS, Config(api_key="k"), client=fake_client(exc=exc))


def test_own_key_client_uses_live_timeout(monkeypatch):
    made = {}

    class FakeAnthropic:
        def __init__(self, **kw):
            made.update(kw)
            self.messages = fake_client(json.dumps({"issues": []})).messages
    monkeypatch.setattr(anthropic, "Anthropic", FakeAnthropic)
    claude_client.live_check(BLOCKS, Config(api_key="k"))
    assert made["timeout"] == shared_data.live()["timeout_seconds"] == 15 and made["max_retries"] == 0
