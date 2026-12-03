"""One lane's stop, start, restart, pause or resume never changes another lane.

wolfctl runs against the stub systemd and python of the verbs tests; the bot side runs
as a module on a temp config, so no real daemon, systemd or database is touched.

Run: APP_ENV=testing pytest wolfbet/tests/test_phase19_lane_isolation.py -q
"""

import json
import os
import sys
import textwrap

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_WOLFBET_DIR = os.path.dirname(_HERE)
for path in (_WOLFBET_DIR, _HERE):
    if path not in sys.path:
        sys.path.insert(0, path)

os.environ.setdefault("APP_ENV", "testing")

import wolfbet as wb  # noqa: E402
from test_phase11i_wolfctl_verbs import (  # noqa: E402,F401
    _lane, _python_calls, _received, _systemctl_calls, _wolfctl, _write, host,
)

# The verbs-test python stub, plus the autostart list a stop by hand leaves behind.
_PYTHON = textwrap.dedent("""\
    #!/bin/sh
    echo "$*" >> "$HOME/python.log"
    case "$*" in
        *"--lane-ids all"*) cat "$HOME/lanes-all.txt" 2>/dev/null || cat "$HOME/lanes.txt"; exit 0 ;;
        *"--lane-ids autostart"*) cat "$HOME/lanes-autostart.txt" 2>/dev/null || cat "$HOME/lanes.txt"; exit 0 ;;
        *--lane-ids*) cat "$HOME/lanes.txt" 2>/dev/null; exit 0 ;;
    esac
    """)


@pytest.fixture
def bot(host):
    _write(os.path.join(host["home"], "wolfbet-bot/venv/bin/python3"), _PYTHON, 0o755)
    _write(os.path.join(host["home"], ".wolfbet_autobot.json"), "{}")
    _write(os.path.join(host["home"], "lanes.txt"), "1 8 10 12\n")
    return host


def _home(host, name):
    return os.path.join(host["home"], name)


# ── wolfctl: a stop by hand sticks ──
def test_stopping_a_lane_marks_it_and_keeps_it_down_after_a_reboot(bot):
    r = _wolfctl(bot, "stop", "8")
    assert r.returncode == 0, r.stderr
    assert any(c.endswith("--lane-stopped 8 on") for c in _python_calls(bot))
    assert _systemctl_calls(bot) == ["--user disable wolfbet-lane@8", "--user stop wolfbet-lane@8"]


def test_starting_a_lane_clears_its_mark_and_starts_only_that_lane(bot):
    _write(_home(bot, "active.txt"), "wolfbet-lane@8\n")
    r = _wolfctl(bot, "start", "8")
    assert r.returncode == 0, r.stderr
    assert any(c.endswith("--lane-stopped 8 off") for c in _python_calls(bot))
    assert _systemctl_calls(bot) == ["--user enable wolfbet-lane@8", "--user start wolfbet-lane@8"]


@pytest.mark.parametrize("verb", ["start", "restart"])
def test_lane_one_coming_up_leaves_stopped_lanes_down(bot, verb):
    _write(_home(bot, "active.txt"), "wolfbet\n")
    r = _wolfctl(bot, verb, "1")
    assert r.returncode == 0, r.stderr
    assert _systemctl_calls(bot) == [f"--user {verb} wolfbet"]
    assert not any("--lane-stopped" in c for c in _python_calls(bot))


def test_a_bot_restart_brings_back_only_lanes_not_stopped_by_hand(bot):
    _write(_home(bot, "lanes-autostart.txt"), "1 12\n")
    r = _wolfctl(bot, "restart")
    assert r.returncode == 0, r.stderr
    calls = _systemctl_calls(bot)
    assert "--user enable --now wolfbet-lane@12" in calls
    assert "--user enable --now wolfbet-lane@8" not in calls
    assert "--user enable --now wolfbet-lane@10" not in calls


# ── wolfctl: a pause sticks until resumed ──
def test_resuming_a_stopped_lane_clears_its_pause(bot):
    _write(_home(bot, ".wolfbet_autobot.lane10.paused"), "")
    r = _wolfctl(bot, "resume", "10")
    assert r.returncode == 0, r.stderr
    assert "lane 10: not running; it starts unpaused" in r.stdout
    assert not os.path.exists(_home(bot, ".wolfbet_autobot.lane10.paused"))


def test_resuming_one_lane_leaves_another_paused(bot):
    _write(_home(bot, ".wolfbet_autobot.lane8.paused"), "")
    _write(_home(bot, ".wolfbet_autobot.lane12.paused"), "")
    _, out8 = _lane(bot, 8)
    r = _wolfctl(bot, "resume", "8")
    assert r.returncode == 0, r.stderr
    assert _received(out8) == ["SIGUSR2"]
    assert os.path.exists(_home(bot, ".wolfbet_autobot.lane12.paused"))


def test_resuming_with_nothing_running_or_paused_still_fails(bot):
    r = _wolfctl(bot, "resume", "8")
    assert r.returncode == 1 and "No running lane matched." in r.stderr


def test_removing_a_lane_drops_its_pause(bot):
    _write(_home(bot, ".wolfbet_autobot.lane12.paused"), "")
    r = _wolfctl(bot, "lane", "remove", "12")
    assert r.returncode == 0, r.stderr
    assert not os.path.exists(_home(bot, ".wolfbet_autobot.lane12.paused"))


# ── wolfctl: reset never archives a database a lane still writes ──
def test_reset_stops_the_lanes_even_when_lane_one_is_down(bot):
    _write(_home(bot, ".wolfbet_autobot.db"), "")
    _write(_home(bot, "active.txt"), "wolfbet-lane@10\n")
    r = _wolfctl(bot, "reset", "--yes")
    assert r.returncode == 0, r.stderr
    calls = _systemctl_calls(bot)
    assert "--user stop wolfbet-lane@10" in calls and "--user stop wolfbet" in calls
    assert not os.path.exists(_home(bot, ".wolfbet_autobot.db"))


# ── bot: the registry mark and the pause marker ──
@pytest.fixture
def lanes(monkeypatch, tmp_path):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"lanes": {"items": {
        "1": {"name": "main"}, "8": {"name": "eight"}, "10": {"name": "ten"}}}}))
    monkeypatch.setattr(wb, "CONFIG_PATH", str(config))
    monkeypatch.setattr(wb, "PAUSE_PATH", str(tmp_path / "paused"))
    monkeypatch.setattr(wb, "state", wb.BotState())
    monkeypatch.setattr(wb, "_backup_pre_registry_config", lambda: None)
    return config


def _lane_ids(monkeypatch, capsys, kind):
    monkeypatch.setattr(sys, "argv", ["wolfbet.py", "--lane-ids", kind])
    wb.main()
    return capsys.readouterr().out.split()


def test_a_lane_marked_stopped_leaves_autostart_and_comes_back_when_cleared(
        lanes, monkeypatch, capsys):
    wb.cmd_lane_stopped(8, True)
    items = json.loads(lanes.read_text())["lanes"]["items"]
    assert items["8"]["stopped"] is True and "stopped" not in items["10"]
    assert _lane_ids(monkeypatch, capsys, "autostart") == ["1", "10"]
    assert _lane_ids(monkeypatch, capsys, "enabled") == ["1", "8", "10"]
    wb.cmd_lane_stopped(8, False)
    assert "stopped" not in json.loads(lanes.read_text())["lanes"]["items"]["8"]
    assert _lane_ids(monkeypatch, capsys, "autostart") == ["1", "8", "10"]


def test_marking_an_unknown_lane_exits_2(lanes, capsys):
    with pytest.raises(SystemExit) as exc:
        wb.cmd_lane_stopped(9, True)
    assert exc.value.code == 2 and "No lane 9." in capsys.readouterr().out


def test_a_paused_lane_starts_paused_and_a_resumed_one_does_not(lanes):
    wb.state.lane = 10
    wb._remember_pause(True)
    marker = wb._lane_path(wb.PAUSE_PATH, 10)
    assert oct(os.stat(marker).st_mode & 0o777) == "0o600"
    wb._restore_pause()
    assert wb.state.paused is True

    wb.state = wb.BotState()
    wb.state.lane = 8
    wb._restore_pause()
    assert wb.state.paused is False

    wb.state.lane = 10
    wb._remember_pause(False)
    assert not os.path.exists(marker)
    wb.state.paused = False
    wb._restore_pause()
    assert wb.state.paused is False


def test_a_config_change_reaches_lanes_2_and_up_while_lane_1_is_down(lanes, monkeypatch, tmp_path):
    lanes.write_text(json.dumps({
        "api_key": "k", "currency": "usdt", "game": "dice", "rule": "over", "multiplier": 2.0,
        "bet_value": 50.49, "base_bet": 0.0001,
        "lanes": {"items": {"1": {"name": "main"}, "8": {"name": "eight"}}}}))
    monkeypatch.setattr(wb, "PID_PATH", str(tmp_path / "no-lane-1.pid"))
    monkeypatch.setattr(wb, "_apply_proxy_to_session", lambda: None)
    signalled = []
    monkeypatch.setattr(wb, "_signal_lane_daemons", lambda lanes=None: signalled.append(lanes) or 1)
    wb.cmd_config_set(["multiplier=2.5"])
    assert signalled == [[8]]
