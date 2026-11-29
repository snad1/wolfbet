"""Server-seed nonce budget: lanes on one key rotate the seed between sessions, and a lane
that still hits "Max nonce achieved" mid-chain resumes the chain on the new seed.

Run: APP_ENV=testing pytest wolfbet/tests/test_phase18_seed_budget.py -q
"""

import json
import os
import sys
import threading
import time

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_WOLFBET_DIR = os.path.dirname(_HERE)
if _WOLFBET_DIR not in sys.path:
    sys.path.insert(0, _WOLFBET_DIR)

os.environ.setdefault("APP_ENV", "testing")

import wolfbet as wb  # noqa: E402
from core import seed_budget as sb  # noqa: E402

SAT = 1e-8
NOW = 1_000_000.0


# ── ledger (pure) ─────────────────────────────────────────
def _ledger(nonce=0, epoch=0, **lanes):
    return {"epoch": epoch, "nonce": nonce,
            "lanes": {k: {"rotate_at": v, "seen": NOW, "bets": 0} for k, v in lanes.items()}}


def test_a_session_adds_its_bets_and_asks_for_rotation_once_the_key_is_due():
    data = sb.record_session(_ledger(nonce=249_990), 13, 0, 9, None, 250_000, NOW)
    assert data["nonce"] == 249_999 and not sb.rotation_pending(data)
    data = sb.record_session(data, 11, 0, 3, None, 250_000, NOW + 1)
    assert data["nonce"] == 250_002 and data["pending_since"] == NOW + 1
    data = sb.record_session(data, 1, 0, 2, None, 250_000, NOW + 2)
    assert data["pending_since"] == NOW + 1
    assert data["lanes"]["13"]["bets"] == 9 and data["lanes"]["11"]["bets"] == 3


def test_the_smallest_live_lane_threshold_wins_and_zero_never_asks():
    data = _ledger(nonce=0, **{"1": 250_000, "12": 0})
    data = sb.record_session(data, 13, 0, 100_000, None, 100_000, NOW)
    assert sb.key_threshold(data, NOW) == 100_000 and sb.rotation_pending(data)
    off = sb.record_session(_ledger(nonce=10**9, **{"1": 0}), 2, 0, 5, None, 0, NOW)
    assert sb.key_threshold(off, NOW) is None and not sb.rotation_pending(off)


def test_a_lane_unseen_for_ten_minutes_no_longer_sets_the_threshold():
    data = _ledger(**{"1": 1_000})
    data["lanes"]["1"]["seen"] = NOW - sb.LANE_STALE_S - 1
    data = sb.record_session(data, 2, 0, 10, None, 250_000, NOW)
    assert sb.key_threshold(data, NOW) == 250_000


def test_an_exact_nonce_from_wolfbet_wins_over_counting():
    data = sb.record_session(_ledger(nonce=500), 1, 0, 3, 4_200, 250_000, NOW)
    assert data["nonce"] == 4_200


def test_a_first_run_on_a_key_rotates_once_to_start_counting_from_zero():
    data = sb.record_session({}, 1, 0, 3, None, 250_000, NOW)
    assert data.get("nonce") is None and sb.rotation_pending(data)
    rotated = sb.mark_rotated(data, NOW)
    assert (rotated["epoch"], rotated["nonce"], rotated["pending_since"]) == (1, 0, None)
    assert rotated["lanes"]["1"]["bets"] == 0


def test_bets_from_a_session_on_an_older_seed_are_dropped():
    data = sb.record_session(_ledger(nonce=10, epoch=3), 1, 2, 50, None, 250_000, NOW)
    assert data["nonce"] == 10


def test_a_refused_rotation_waits_before_the_next_try():
    data = sb.mark_attempt(_ledger(), NOW)
    assert not sb.may_attempt(data, NOW + 1)
    assert sb.may_attempt(data, NOW + sb.RETRY_ROTATION_S)


# ── files and locks ───────────────────────────────────────
def test_the_ledger_round_trips_and_a_broken_file_reads_as_empty(tmp_path):
    path = str(tmp_path / "ledger.json")
    assert sb.read_ledger(path) == {}
    sb.update_ledger(path, lambda d: {**d, "nonce": 7})
    assert sb.read_ledger(path)["nonce"] == 7
    with open(path, "w") as f:
        f.write("{not json")
    assert sb.read_ledger(path) == {}
    assert sb.update_ledger(path, lambda d: {**d, "epoch": 1}) == {"epoch": 1}


def test_the_exclusive_lock_waits_for_every_lane_mid_session(tmp_path):
    path = str(tmp_path / "gate.lock")
    lane_a, lane_b = sb.SessionGate(path), sb.SessionGate(path)
    lane_a.enter()
    lane_b.enter()
    with sb.SessionGate(path).exclusive() as alone:
        assert alone is False
    lane_a.leave()
    with sb.SessionGate(path).exclusive() as alone:
        assert alone is False
    lane_b.leave()
    with sb.SessionGate(path).exclusive() as alone:
        assert alone is True


def test_the_per_key_path_matches_the_autostart_lock_rule():
    assert sb.key_path("/h/.x.json", None, "default") == "/h/.x.json"
    assert sb.key_path("/h/.x.json", "default", "default") == "/h/.x.json"
    assert sb.key_path("/h/.x.json", "lakai", "default") == "/h/.x.lakai.json"


# ── lane side ─────────────────────────────────────────────
@pytest.fixture
def lane(monkeypatch):
    """A fresh lane 13 on the main key, dice-auto Martingale, with no real HTTP."""
    monkeypatch.setattr(wb, "state", wb.BotState())
    s = wb.state
    s.lane, s.key_ref, s.running = 13, wb.VAULT_KEY_ID, True
    s.game, s.strategy_key, s.strategy = "dice-auto", "2", "Martingale"
    s.base_bet = s.current_bet = 1 * SAT
    s.loss_mult, s.multiplier, s.bet_value = 2.0, 2.0, 50.49
    s.recurring_delay = 0
    rotations = []

    def _rotate():
        rotations.append(time.time())
        return True

    monkeypatch.setattr(wb, "_rotate_server_seed", _rotate)
    monkeypatch.setattr(time, "sleep", lambda *_: None)
    return rotations


def _ledger_file():
    return wb._seed_paths()[0]


def _write_ledger(data):
    with open(_ledger_file(), "w") as f:
        json.dump(data, f)


def test_a_due_key_rotates_at_session_start_when_no_lane_is_mid_session(lane):
    _write_ledger({"epoch": 4, "nonce": 250_100, "pending_since": time.time(), "lanes": {}})
    wb._seed_session_enter()
    assert len(lane) == 1
    data = sb.read_ledger(_ledger_file())
    assert (data["epoch"], data["nonce"], data["pending_since"]) == (5, 0, None)
    assert wb.state._seed_gate.held and wb.state._seed_epoch == 5
    assert wb.state.seed_view["nonce"] == 0
    wb._seed_session_leave()


def test_a_due_key_waits_for_a_lane_mid_session_then_defers(lane, monkeypatch, caplog):
    _write_ledger({"epoch": 0, "nonce": 300_000, "pending_since": NOW, "lanes": {}})
    sibling = sb.SessionGate(wb._seed_paths()[1])
    sibling.enter()
    clock = iter([NOW + 1, NOW + 2, NOW + sb.ROTATION_WAIT_S + 1] + [NOW + 100] * 50)
    monkeypatch.setattr(time, "time", lambda: next(clock))
    wb._seed_session_enter()
    assert lane == []
    assert "SEED ROTATION deferred" in caplog.text
    assert sb.rotation_pending(sb.read_ledger(_ledger_file()))
    wb._seed_session_leave()
    sibling.leave()


def test_session_end_counts_bets_or_takes_the_exact_nonce(lane):
    _write_ledger({"epoch": 0, "nonce": 1_000, "lanes": {}})
    wb._seed_session_enter()
    wb.state.total_bets = 9
    wb._seed_session_leave()
    assert sb.read_ledger(_ledger_file())["nonce"] == 1_009
    assert wb.state.seed_view["exact"] is False and wb.state.seed_view["lane_bets"] == 9

    wb._seed_session_enter()
    wb.state.total_bets = 4
    wb.state._seed_nonce = "77777"
    wb._seed_session_leave()
    assert sb.read_ledger(_ledger_file())["nonce"] == 77_777
    assert wb.state.seed_view["exact"] is True


def test_the_bet_loop_keeps_the_nonce_wolfbet_reports(lane, monkeypatch):
    s = wb.state
    s._auto_uuid = "u"
    monkeypatch.setattr(wb, "_db_save_session", lambda: None)
    monkeypatch.setattr(wb, "_get_streak_delay", lambda: 0)

    def _bet(_amount):
        s.running = False
        return {"bet": {"state": "loss", "amount": "0.00000001", "profit": "-0.00000001",
                        "result_value": 10, "nonce": 123_456},
                "userBalance": {"amount": "1.0"}}

    monkeypatch.setattr(wb, "api_place_bet", _bet)
    monkeypatch.setattr(wb, "_db_save_bet_dispatch", lambda *a, **k: None)
    wb.betting_loop()
    assert s._seed_nonce == 123_456


def test_two_lanes_that_hit_max_nonce_rotate_the_seed_once(lane):
    _write_ledger({"epoch": 2, "nonce": 900_000, "lanes": {}})
    wb.state._seed_epoch = 2
    wb._rotate_seed_once("max_nonce")
    sibling_epoch = 2
    wb.state._seed_epoch = sibling_epoch
    wb._rotate_seed_once("max_nonce")
    assert len(lane) == 1
    assert sb.read_ledger(_ledger_file())["epoch"] == 3 and wb.state._seed_epoch == 3


def test_racing_lanes_rotate_once(lane):
    _write_ledger({"epoch": 0, "nonce": 900_000, "lanes": {}})
    path = _ledger_file()
    rotated = []

    def _lane():
        def change(d):
            if int(d.get("epoch") or 0) != 0:
                return d
            rotated.append(1)
            return sb.mark_rotated(d, NOW)
        sb.update_ledger(path, change)

    threads = [threading.Thread(target=_lane) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert rotated == [1] and sb.read_ledger(path)["epoch"] == 1


# ── max nonce mid-chain: resume, never stop ───────────────
def _lane13_mid_chain(s):
    """Lane 13 on 2026-11-29: seven losses in, WolfBet refuses the next bet with max nonce."""
    s._auto_uuid = None
    s.last_stop_reason = "max_nonce"
    s.current_streak = -7
    s.profit = -127 * SAT
    s.total_bets = 9
    s.current_bet = 128 * SAT


def test_max_nonce_mid_chain_resumes_the_chain_on_a_new_seed(lane, monkeypatch):
    s = wb.state
    _lane13_mid_chain(s)
    _write_ledger({"epoch": 0, "nonce": 10, "lanes": {}})
    payloads = []

    def _start():
        payloads.append(wb._build_auto_start_payload())
        s._auto_uuid = "fresh"
        return True

    def _bet(_amount):
        s.running = False
        return None

    monkeypatch.setattr(wb, "api_auto_stop", lambda: None)
    monkeypatch.setattr(wb, "api_auto_start", _start)
    monkeypatch.setattr(wb, "api_place_bet", _bet)
    monkeypatch.setattr(wb, "_db_save_session", lambda: None)
    monkeypatch.setattr(wb, "_get_streak_delay", lambda: 0)
    wb.betting_loop()
    assert not s.status.startswith("STOPPED")
    assert len(lane) == 1
    assert payloads[0]["amount"] == f"{128 * SAT:.8f}"
    assert (s.current_streak, s.profit, s.current_bet) == (-7, -127 * SAT, 128 * SAT)
    assert s._resume_base == 128 * SAT
    assert wb._active_base_bet() == 1 * SAT


def test_the_win_that_closes_a_resumed_chain_sends_the_next_cycle_back_to_base(lane, monkeypatch):
    s = wb.state
    s._auto_uuid, s._resume_base = "resumed", 128 * SAT
    s.current_streak, s.profit, s.current_bet = -7, -127 * SAT, 128 * SAT
    monkeypatch.setattr(wb, "_db_save_session", lambda: None)
    monkeypatch.setattr(wb, "_get_streak_delay", lambda: 0)

    def _bet(_amount):
        s.running = False
        return {"bet": {"state": "win", "amount": f"{128 * SAT:.8f}", "profit": f"{128 * SAT:.8f}",
                        "result_value": 90}, "userBalance": {"amount": "1.0"}}

    monkeypatch.setattr(wb, "api_place_bet", _bet)
    wb.betting_loop()
    assert s._resume_base == 0.0 and s._resume_reset is True and s._auto_uuid is None
    assert s.current_bet == pytest.approx(1 * SAT)
    assert wb._build_auto_start_payload()["amount"] == f"{1 * SAT:.8f}"


def test_expired_mid_chain_still_stops(lane, monkeypatch):
    s = wb.state
    _lane13_mid_chain(s)
    s.last_stop_reason = "expired"
    monkeypatch.setattr(wb, "_db_save_session", lambda: None)
    monkeypatch.setattr(wb, "_get_streak_delay", lambda: 0)
    monkeypatch.setattr(wb, "_recover_expired_session", lambda: pytest.fail("must not restart"))
    wb.betting_loop()
    assert s.status.startswith("STOPPED: Auto-cycle lost mid-chain")


# ── config + monitor ──────────────────────────────────────
def test_seed_rotate_at_is_a_lane_setting_with_a_safe_default(lane):
    assert wb.state.seed_rotate_at == 250_000
    assert wb._SETTINGS["seed_rotate_at"] == ("lane", True)
    wb._apply_mutation({"seed_rotate_at": "100000"})
    assert wb.state.seed_rotate_at == 100_000
    wb._apply_mutation({"seed_rotate_at": "off"})
    assert wb.state.seed_rotate_at == 0
    with pytest.raises(ValueError):
        wb._apply_mutation({"seed_rotate_at": "-5"})


def test_the_monitor_shows_the_key_nonce_against_its_threshold():
    row = wb._build_config_progress_row(
        {"seed": {"nonce": 41_230, "rotate_at": 250_000, "exact": False}})
    assert "41,230/250,000 counted" in row
    assert "no goals set" in wb._build_config_progress_row({"seed": {}})
