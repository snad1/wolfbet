"""A bet WolfBet answers but refuses stops the lane after a run of refusals, naming the amount
and WolfBet's reason; a refusal followed by a landed bet, a timeout or a 429 keeps it betting.

Run: APP_ENV=testing .venv-test/bin/python -m pytest wolfbet/tests/test_refused_bet.py -q
"""

import requests

import wolfbet as wb
from tests.test_phase9b_insufficient_400 import _no_side_effects, _reset_state, _Resp

TOO_SMALL = '{"error":{"message":"Amount is too small."}}'
REASON = "WolfBet refused the bet (0.00010000 USDT): Amount is too small"


def _flat_dice():
    _reset_state()
    s = wb.state
    s.game = "dice"
    s._auto_uuid = None
    s.refused_run = 0
    s.strategy_key, s.strategy = "1", "Flat Bet"


def _script(monkeypatch, replies):
    """Answer each bet POST with the next reply; an exception instance is raised."""
    replies = list(replies)

    def post(*_a, **_k):
        reply = replies.pop(0) if replies else None
        if reply is None:
            wb.state.running = False
            raise requests.exceptions.Timeout()
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(wb._http_session, "post", post)
    return replies


def test_a_200_refusal_names_the_amount_and_counts(monkeypatch):
    _flat_dice()
    _no_side_effects(monkeypatch)
    _script(monkeypatch, [_Resp(200, TOO_SMALL), _Resp(400, TOO_SMALL)])
    assert wb.api_place_bet(0.0001) is None
    assert wb.state.last_error == REASON
    assert wb.api_place_bet(0.0001) is None
    assert wb.state.refused_run == 2
    assert wb.state._insufficient_balance is False


def test_a_run_of_refusals_stops_the_lane_with_the_reason(monkeypatch):
    _flat_dice()
    _no_side_effects(monkeypatch)
    left = _script(monkeypatch, [_Resp(200, TOO_SMALL)] * wb.REFUSED_STOP + [_Resp(200, "{}")])
    wb.betting_loop()
    assert wb.state.running is False
    assert wb.state.status == f"STOPPED: {REASON}"
    assert len(left) == 1


def test_timeouts_and_rate_limits_do_not_count(monkeypatch):
    _flat_dice()
    _no_side_effects(monkeypatch)
    busy = [requests.exceptions.Timeout(), _Resp(429, "{}")] * wb.REFUSED_STOP
    for reply in busy:
        _script(monkeypatch, [reply])
        wb.api_place_bet(0.0001)
    assert wb.state.refused_run == 0
    assert not wb._refused_out()
