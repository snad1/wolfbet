"""/web sends the one-time dashboard link, and says when it isn't set up.

The link and its token are tested in casino-shared (tests/test_tg_dashboard_link.py).

Run: APP_ENV=testing .venv-test/bin/python -m pytest wolfbet/tests/test_phase11q_tg_dashboard_link.py -q
"""

import asyncio
import json
import os
import sys
import types

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_WOLFBET_DIR = os.path.dirname(_HERE)
if _WOLFBET_DIR not in sys.path:
    sys.path.insert(0, _WOLFBET_DIR)

os.environ.setdefault("APP_ENV", "testing")

from tg import config as tg_config  # noqa: E402
from tg import control_socket as ctl  # noqa: E402
from tg import handlers as tg_handlers  # noqa: E402

SECRET = "test-dashboard-link-0123456789abcdefXYZ-q8"


class _Message:
    def __init__(self):
        self.replies = []

    async def reply_text(self, text, **kw):
        self.replies.append(text)


def _update(uid=42):
    message = _Message()
    return types.SimpleNamespace(
        message=message, effective_user=types.SimpleNamespace(id=uid, username="u")
    ), message


def test_web_sends_the_dashboard_link_when_configured(monkeypatch):
    monkeypatch.setattr(tg_config, "DASHBOARD_URL", "https://dash.example.com")
    monkeypatch.setattr(tg_config, "DASHBOARD_SECRET", SECRET)
    update, message = _update()
    asyncio.run(tg_handlers.cmd_web(update, None))
    assert "https://dash.example.com/tg/login#token=" in message.replies[0]
    assert "works once" in message.replies[0]


@pytest.mark.parametrize("url,secret", [("", SECRET), ("https://d", ""), ("https://d", "weak")])
def test_web_says_it_is_not_set_up_and_sends_no_link(monkeypatch, url, secret):
    monkeypatch.setattr(tg_config, "DASHBOARD_URL", url)
    monkeypatch.setattr(tg_config, "DASHBOARD_SECRET", secret)
    update, message = _update()
    asyncio.run(tg_handlers.cmd_web(update, None))
    assert message.replies == ["The web dashboard isn't set up yet."]


# ── config: the saved settings, never the API key or proxy ──
NOW_MS = 1_795_200_000_000
TOKEN = b"test-control-token-0123456789abcdefXYZ"


def _ask(cmd, args):
    server = ctl.ControlServer(TOKEN, "/unused", app=None, clock=lambda: NOW_MS / 1000)
    fields = {"proto": 1, "id": f"c{args.get('uid')}", "cmd": cmd, "args": args, "ts": NOW_MS}
    fields["mac"] = ctl.sign(TOKEN, fields)
    reply, _code = asyncio.run(server.process(json.dumps(fields).encode() + b"\n"))
    return json.loads(reply)


def test_config_returns_the_users_own_settings_without_secrets(monkeypatch):
    store = {
        7: {"api_key": "k" * 40, "proxy": "http://user:pw@host:1", "currency": "btc",
            "max_loss": 0.5, "custom_rules_text": "if loss then x2", "not_a_config_key": 1},
        8: {"currency": "eth"},
    }
    monkeypatch.setattr(tg_handlers, "load_user_config", lambda uid: dict(store.get(uid, {})))
    reply = _ask("config", {"uid": 7})
    assert reply["data"] == {"config": {"currency": "btc", "max_loss": 0.5,
                                        "custom_rules_text": "if loss then x2"}}
    assert _ask("config", {"uid": 8})["data"] == {"config": {"currency": "eth"}}
    assert _ask("config", {"uid": 7, "slot": 1})["error"] == {"code": "bad_request"}
