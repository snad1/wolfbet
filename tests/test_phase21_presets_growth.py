"""A Martingale whose bet can't grow is refused; lanes run from shared presets.

WolfBet rounds a raised bet to the nearest satoshi, so 0.00000001 x 1.26 stays
0.00000001 and the Martingale never recovers a loss.

Run: APP_ENV=testing pytest wolfbet/tests/test_phase21_presets_growth.py -q
"""

import json
import os
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_WOLFBET_DIR = os.path.dirname(_HERE)
if _WOLFBET_DIR not in sys.path:
    sys.path.insert(0, _WOLFBET_DIR)

os.environ.setdefault("APP_ENV", "testing")

import wolfbet as wb
from core.session_rules import (
    config_errors,
    growth_errors,
    min_growing_base,
    payout_errors,
)

STUCK = ("Martingale can't grow: 0.00000001 × 1.26 rounds back to 0.00000001. "
         "Use a base bet of at least 0.00000002, or a larger loss mult.")

_ATTRS = ("lane", "lanes_count", "split_lanes", "key_lanes", "key_ref", "proxy_ref", "lane_split",
          "base_bet", "current_bet", "current_balance", "basebet_pct", "base_bet_disk",
          "base_bet_split", "strategy_key", "loss_mult", "game", "no_growth", "profit",
          "hybrid_recover_at", "hybrid_recover_strategy", "hybrid_recover_bet", "lane_name")

BASE = {"api_key": "k", "currency": "usdt", "game": "dice-auto", "rule": "over",
        "multiplier": 2.0, "bet_value": 50.49, "base_bet": 0.00000007,
        "strategy": "Martingale", "strategy_key": "2", "loss_mult": 1.26,
        "recurring": True, "streak_reset_losses": 1}


@pytest.fixture(autouse=True)
def _restore(monkeypatch):
    keys = set(_ATTRS) | set(wb._CONFIG_KEYS) | set(wb._STREAK_TUPLE_KEYS)
    saved = {a: getattr(wb.state, a, None) for a in keys}
    monkeypatch.setattr(wb, "STATE_PATH", wb.STATE_PATH)
    monkeypatch.setattr(wb, "PID_PATH", wb.PID_PATH)
    monkeypatch.setattr(wb, "_apply_proxy_to_session", lambda: None)
    monkeypatch.setattr(wb, "_signal_lane_daemons", lambda *a, **k: 0)
    fmt = wb._log_handler.formatter
    wb.state.lane = 1
    yield
    for a, v in saved.items():
        setattr(wb.state, a, v)
    wb._log_handler.setFormatter(fmt)


def _config(monkeypatch, tmp_path, data):
    path = str(tmp_path / "cfg.json")
    with open(path, "w") as f:
        json.dump(data, f)
    monkeypatch.setattr(wb, "CONFIG_PATH", path)
    return path


def _lanes(*overrides):
    """A registry of lanes 1, 8 and 12; overrides is {lane: {key: value}}."""
    ov = dict(overrides[0]) if overrides else {}
    return {"split": "none", "next_id": 13, "items": {
        str(k): {"name": f"Lane {k}", "enabled": True, "overrides": ov.get(k, {})}
        for k in (1, 8, 12)}}


def _refused(pairs) -> None:
    with pytest.raises(SystemExit) as e:
        wb.cmd_config_set(pairs)
    assert e.value.code == 2


def _out(capsys) -> str:
    """Printed text with the terminal's line wrapping undone."""
    return " ".join(capsys.readouterr().out.split())


# ── the rounding rule ─────────────────────────────────────
@pytest.mark.parametrize("mult, least", [(1.26, 0.00000002), (2.0, 0.00000001),
                                         (1.5, 0.00000002), (1.1, 0.00000006)])
def test_the_smallest_base_that_grows(mult, least):
    assert min_growing_base(mult) == least


@pytest.mark.parametrize("mult", [1.0, 0.5, 1.004, None])
def test_a_multiplier_that_never_raises_has_no_growing_base(mult):
    assert min_growing_base(mult) is None


def test_the_measured_lane_progression_grows_and_one_satoshi_does_not():
    assert growth_errors({"strategy_key": "2", "base_bet": 0.00000007, "loss_mult": 1.26}) == []
    assert growth_errors({"strategy_key": "2", "base_bet": 0.00000001, "loss_mult": 1.26}) == [STUCK]


@pytest.mark.parametrize("key", ["2", "6", "7"])
def test_every_strategy_that_raises_after_a_loss_is_checked(key):
    assert growth_errors({"strategy_key": key, "base_bet": 1e-8, "loss_mult": 1.26}) == [STUCK]


@pytest.mark.parametrize("key", ["1", "3", "4", "5", "8"])
def test_strategies_that_do_not_raise_after_a_loss_are_left_alone(key):
    assert growth_errors({"strategy_key": key, "base_bet": 1e-8, "loss_mult": 1.26}) == []


def test_the_recovery_phase_is_checked_with_its_first_bet():
    cfg = {"strategy_key": "1", "base_bet": 1e-8, "loss_mult": 1.26, "hybrid_recover_at": 1e-6,
           "hybrid_recover_strategy": "2", "hybrid_recover_bet": 1}
    assert growth_errors(cfg) == [STUCK.replace("a base bet", "a first recovery bet")]
    assert growth_errors({**cfg, "hybrid_recover_bet": 2}) == []


def test_a_base_bet_sized_from_the_balance_is_not_checked_at_start():
    cfg = {"strategy_key": "2", "base_bet": 1e-8, "loss_mult": 1.26}
    assert STUCK in config_errors(cfg)
    assert STUCK not in config_errors({**cfg, "basebet_pct": 0.001})


# ── saving ────────────────────────────────────────────────
def test_saving_a_base_that_cannot_grow_is_refused_and_nothing_is_written(monkeypatch, tmp_path,
                                                                           capsys):
    path = _config(monkeypatch, tmp_path, dict(BASE))
    _refused(["base_bet=0.00000001"])
    assert f"Base: {STUCK}" in _out(capsys)
    assert json.load(open(path))["base_bet"] == 0.00000007


def test_saving_a_lane_that_cannot_grow_names_the_lane(monkeypatch, tmp_path, capsys):
    path = _config(monkeypatch, tmp_path, {**BASE, "lanes": _lanes()})
    _refused(["lane12.base_bet=0.00000001"])
    assert f"Lane 12: {STUCK}" in _out(capsys)
    assert json.load(open(path))["lanes"]["items"]["12"]["overrides"] == {}


def test_a_lane_already_wrong_does_not_block_fixing_another(monkeypatch, tmp_path):
    path = _config(monkeypatch, tmp_path,
                   {**BASE, "lanes": _lanes({1: {}, 12: {"base_bet": 1e-8}})})
    wb.cmd_config_set(["lane8.max_wins=3"])
    assert json.load(open(path))["lanes"]["items"]["8"]["overrides"]["max_wins"] == 3
    wb.cmd_config_set(["lane12.base_bet=0.00000002"])
    assert json.load(open(path))["lanes"]["items"]["12"]["overrides"]["base_bet"] == 2e-8


def test_a_lane_falling_back_to_a_wrong_base_is_refused(monkeypatch, tmp_path, capsys):
    _config(monkeypatch, tmp_path, {**BASE, "base_bet": 1e-8,
                                    "lanes": _lanes({8: {"base_bet": 7e-8}})})
    _refused(["lane8.base_bet=default"])
    assert f"Lane 8: {STUCK}" in _out(capsys)


def test_a_larger_loss_mult_makes_one_satoshi_grow(monkeypatch, tmp_path):
    path = _config(monkeypatch, tmp_path, dict(BASE))
    wb.cmd_config_set(["base_bet=0.00000001", "loss_mult=2"])
    assert json.load(open(path))["base_bet"] == 1e-8


# ── starting ──────────────────────────────────────────────
def test_a_saved_config_that_cannot_grow_refuses_to_start(monkeypatch, tmp_path, capsys):
    _config(monkeypatch, tmp_path, {**BASE, "base_bet": 1e-8})
    assert wb.load_config()
    with pytest.raises(SystemExit) as e:
        wb._exit_on_session_rule_errors(exit_code=0)
    assert e.value.code == 0
    assert STUCK in _out(capsys)


# ── base bet % sizing ─────────────────────────────────────
def _sized(pct, balance):
    wb.state.base_bet, wb.state.current_bet = 7e-8, 7e-8
    wb.state.basebet_pct, wb.state.current_balance = pct, balance
    wb.state.strategy_key, wb.state.loss_mult = "2", 1.26
    wb.state.hybrid_recover_at, wb.state.no_growth = None, ""
    wb.state.split_lanes, wb.state.lane_split = 1, "none"
    wb._apply_basebet_pct()


def test_a_sized_base_that_cannot_grow_stops_the_session_for_good(monkeypatch):
    monkeypatch.setattr(wb.state, "profit", 0.0)
    _sized(0.0001, 0.0001)
    stop, reason = wb.should_stop()
    assert stop and reason.startswith(f"{wb.NO_GROWTH_REASON}: 0.00000001 × 1.26")
    assert not wb._should_recurring_restart(reason)


def test_a_sized_base_that_grows_keeps_betting():
    _sized(0.0001, 0.001)
    assert wb.state.base_bet == 1e-7 and wb.state.no_growth == ""


# ── presets ───────────────────────────────────────────────
def _signals(monkeypatch) -> list:
    sent: list = []
    monkeypatch.setattr(wb, "_signal_lane_daemons",
                        lambda lanes=None: sent.append(sorted(lanes or [])) or 0)
    return sent


def _saved(path) -> dict:
    with open(path) as f:
        return json.load(f)


def test_a_preset_is_created_edited_and_trimmed(monkeypatch, tmp_path):
    path = _config(monkeypatch, tmp_path, {**BASE, "lanes": _lanes()})
    wb.cmd_config_set(["preset.dice-2gale.base_bet=0.00000002", "preset.dice-2gale.max_wins=4"])
    assert _saved(path)["presets"] == {"dice-2gale": {"base_bet": 2e-8, "max_wins": 4}}
    wb.cmd_config_set(["preset.dice-2gale.max_wins=default", "preset.dice-2gale.loss_mult=1.5"])
    assert _saved(path)["presets"]["dice-2gale"] == {"base_bet": 2e-8, "loss_mult": 1.5}
    assert _saved(path)["base_bet"] == 7e-8                          # Base untouched


def test_lanes_pick_a_preset_and_go_back_to_base(monkeypatch, tmp_path):
    path = _config(monkeypatch, tmp_path, {**BASE, "lanes": _lanes(),
                                           "presets": {"dice-2gale": {"base_bet": 2e-8}}})
    wb.cmd_config_set(["lane1.preset=dice-2gale", "lane12.preset=dice-2gale"])
    raw = _saved(path)
    assert [raw["lanes"]["items"][k].get("preset") for k in ("1", "8", "12")] == \
        ["dice-2gale", None, "dice-2gale"]
    assert wb._lane_config(raw, 1)["base_bet"] == wb._lane_config(raw, 12)["base_bet"] == 2e-8
    assert wb._lane_config(raw, 8)["base_bet"] == 7e-8
    show = wb._config_show_data()
    assert show["lane_presets"] == {"1": "dice-2gale", "12": "dice-2gale"}
    assert show["presets"] == {"dice-2gale": {"base_bet": 2e-8}}
    assert show["config"]["base_bet"] == 7e-8                         # Base, not lane 1's preset
    wb.cmd_config_set(["lane12.preset=default"])
    assert "preset" not in _saved(path)["lanes"]["items"]["12"]


def test_a_lane_tweak_wins_over_its_preset(monkeypatch, tmp_path):
    path = _config(monkeypatch, tmp_path, {**BASE, "lanes": _lanes(),
                                           "presets": {"dice-2gale": {"game": "dice-auto"}}})
    wb.cmd_config_set(["lane12.preset=dice-2gale", "lane12.game=limbo-auto"])
    assert wb._lane_config(_saved(path), 12)["game"] == "limbo-auto"


def test_lane_one_takes_its_own_values_on_top_of_its_preset(monkeypatch, tmp_path):
    path = _config(monkeypatch, tmp_path, {**BASE, "lanes": _lanes(),
                                           "presets": {"dice-2gale": {"base_bet": 2e-8}}})
    wb.cmd_config_set(["lane1.preset=dice-2gale", "lane1.base_bet=0.00000258"])
    raw = _saved(path)
    assert wb._lane_config(raw, 1)["base_bet"] == 2.58e-6
    assert raw["base_bet"] == 7e-8                                     # Base untouched
    assert wb._config_show_data()["lane_overrides"]["1"] == {"base_bet": 2.58e-6}
    wb.cmd_lane_add("copy-of-1")
    copy = next(e for e in _saved(path)["lanes"]["items"].values() if e["name"] == "copy-of-1")
    assert copy["overrides"] == {"base_bet": 2.58e-6}
    wb.cmd_config_set(["lane1.base_bet=default"])
    assert wb._lane_config(_saved(path), 1)["base_bet"] == 2e-8


def test_picking_a_preset_that_does_not_exist_is_refused(monkeypatch, tmp_path, capsys):
    _config(monkeypatch, tmp_path, {**BASE, "lanes": _lanes()})
    _refused(["lane12.preset=nope"])
    assert "there is no preset nope" in _out(capsys)


def test_a_preset_in_use_can_not_be_deleted(monkeypatch, tmp_path, capsys):
    lanes = _lanes()
    lanes["items"]["12"]["preset"] = "dice-2gale"
    path = _config(monkeypatch, tmp_path, {**BASE, "lanes": lanes,
                                           "presets": {"dice-2gale": {"base_bet": 2e-8}}})
    _refused(["preset.dice-2gale=delete"])
    assert "Preset dice-2gale is in use by lane(s) 12" in _out(capsys)
    wb.cmd_config_set(["lane12.preset=default", "preset.dice-2gale=delete"])
    assert _saved(path)["presets"] == {}


def test_a_preset_that_cannot_grow_is_refused(monkeypatch, tmp_path, capsys):
    _config(monkeypatch, tmp_path, {**BASE, "lanes": _lanes()})
    _refused(["preset.dice-2gale.base_bet=0.00000001"])
    assert f"Preset dice-2gale: {STUCK}" in _out(capsys)


def test_editing_a_preset_reloads_only_its_lanes_and_the_preview_lists_them(monkeypatch, tmp_path):
    lanes = _lanes()
    for k in ("1", "12"):
        lanes["items"][k]["preset"] = "dice-2gale"
    path = _config(monkeypatch, tmp_path, {**BASE, "lanes": lanes,
                                           "presets": {"dice-2gale": {"base_bet": 2e-8}}})
    plan = wb._config_set_plan(["preset.dice-2gale.loss_mult=1.5"])
    data = wb._config_dry_run_data(plan)
    assert data["presets"] == {"dice-2gale": [
        {"key": "loss_mult", "old": None, "new": 1.5, "apply": "restart", "removed": False}]}
    assert data["lanes"] == {lane: [{"key": "loss_mult", "old": 1.26, "new": 1.5,
                                     "apply": "restart", "removed": False}]
                             for lane in ("1", "12")}
    assert data["base"] == []
    assert "presets" not in _saved(path) or _saved(path)["presets"]["dice-2gale"] == {"base_bet": 2e-8}
    sent = _signals(monkeypatch)
    wb.cmd_config_set(["preset.dice-2gale.loss_mult=1.5"])
    assert sent == [[1, 12]]


def test_moving_a_lane_to_a_preset_previews_every_value_it_changes(monkeypatch, tmp_path):
    _config(monkeypatch, tmp_path, {**BASE, "lanes": _lanes(),
                                    "presets": {"limbo-lakai": {"game": "limbo-auto",
                                                                "max_wins": 3}}})
    data = wb._config_dry_run_data(wb._config_set_plan(["lane8.preset=limbo-lakai"]))
    rows = {r["key"]: r for r in data["lanes"]["8"]}
    assert rows["preset"] == {"key": "preset", "old": None, "new": "limbo-lakai",
                              "removed": False, "apply": "restart"}
    assert (rows["game"]["old"], rows["game"]["new"]) == ("dice-auto", "limbo-auto")
    assert (rows["max_wins"]["old"], rows["max_wins"]["new"]) == (None, 3)


def test_saving_base_with_lane_one_on_a_preset_never_writes_the_preset_into_base(monkeypatch,
                                                                                 tmp_path):
    lanes = _lanes()
    lanes["items"]["1"]["preset"] = "dice-2gale"
    path = _config(monkeypatch, tmp_path, {**BASE, "lanes": lanes,
                                           "presets": {"dice-2gale": {"base_bet": 2e-8,
                                                                      "loss_mult": 1.5}}})
    wb.cmd_config_set(["max_wins=9"])
    raw = _saved(path)
    assert (raw["base_bet"], raw["loss_mult"], raw["max_wins"]) == (7e-8, 1.26, 9)
    assert raw["presets"]["dice-2gale"] == {"base_bet": 2e-8, "loss_mult": 1.5}


def test_a_lane_whose_preset_is_gone_runs_from_base(monkeypatch, tmp_path):
    lanes = _lanes()
    lanes["items"]["12"]["preset"] = "gone"
    _config(monkeypatch, tmp_path, {**BASE, "lanes": lanes})
    raw = wb._read_config_raw()
    assert wb._lane_config(raw, 12)["base_bet"] == 7e-8
    assert wb._config_show_data()["lane_presets"] == {}


def test_old_presets_are_imported_once_without_a_proxy(monkeypatch, tmp_path):
    path = _config(monkeypatch, tmp_path, dict(BASE))
    old = str(tmp_path / "presets.json")
    monkeypatch.setattr(wb, "PRESET_PATH", old)
    with open(old, "w") as f:
        json.dump({"2galedice": {"base_bet": 2e-8, "proxy": "http://u:p@h:1", "currency": "btc",
                                 "purge_days": 3, "streak_delay_loss": "4:2.0"},
                   "Bad Name": {"base_bet": 1}}, f)
    assert sorted(wb.list_presets()) == ["2galedice"]
    preset = _saved(path)["presets"]["2galedice"]
    assert preset == {"base_bet": 2e-8, "currency": "btc", "streak_delay_loss": "4:2.0"}
    assert not os.path.exists(old) and os.path.exists(old + ".imported")
    assert sorted(wb.list_presets()) == ["2galedice"]                # second read: nothing new


def test_the_wizard_preset_is_the_same_preset_lanes_use(monkeypatch, tmp_path):
    path = _config(monkeypatch, tmp_path, dict(BASE))
    assert wb.load_config(base_only=True)
    wb.save_preset("Dice-2Gale")
    assert "dice-2gale" in _saved(path)["presets"]
    assert "proxy" not in _saved(path)["presets"]["dice-2gale"]
    with pytest.raises(ValueError, match="preset name"):
        wb.save_preset("bad name")


# ── Limbo payout decimals ─────────────────────────────────
LIMBO = {**BASE, "game": "limbo-auto", "multiplier": 1.24, "base_bet": 0.00000007}
SCALE = "Limbo takes a payout with at most 2 decimals: use 1.23 or 1.24."


@pytest.mark.parametrize("game", ["limbo", "limbo-auto"])
def test_a_limbo_payout_with_more_than_two_decimals_is_an_error(game):
    assert payout_errors({"game": game, "multiplier": 1.2346}) == [SCALE]


@pytest.mark.parametrize("cfg", [{"game": "limbo-auto", "multiplier": 1.23},
                                 {"game": "limbo", "multiplier": 2},
                                 {"game": "dice-auto", "multiplier": 1.2346}])
def test_two_decimals_on_limbo_and_any_payout_on_dice_are_fine(cfg):
    assert payout_errors(cfg) == []


def test_saving_a_limbo_base_payout_with_four_decimals_is_refused(monkeypatch, tmp_path, capsys):
    path = _config(monkeypatch, tmp_path, dict(LIMBO))
    _refused(["multiplier=1.2346"])
    assert f"Base: {SCALE}" in _out(capsys)
    assert json.load(open(path))["multiplier"] == 1.24


def test_saving_a_limbo_lane_payout_with_four_decimals_names_the_lane(monkeypatch, tmp_path,
                                                                      capsys):
    path = _config(monkeypatch, tmp_path,
                   {**BASE, "lanes": _lanes({12: {"game": "limbo-auto", "multiplier": 1.24}})})
    _refused(["lane12.multiplier=1.2346"])
    assert f"Lane 12: {SCALE}" in _out(capsys)
    assert json.load(open(path))["lanes"]["items"]["12"]["overrides"]["multiplier"] == 1.24


def test_moving_a_lane_with_four_decimals_onto_limbo_is_refused(monkeypatch, tmp_path, capsys):
    _config(monkeypatch, tmp_path,
            {**BASE, "lanes": _lanes({12: {"multiplier": 1.2346}})})
    _refused(["lane12.game=limbo-auto"])
    assert f"Lane 12: {SCALE}" in _out(capsys)


def test_a_limbo_preset_payout_with_four_decimals_is_refused(monkeypatch, tmp_path, capsys):
    _config(monkeypatch, tmp_path, {**BASE, "lanes": _lanes()})
    _refused(["preset.limbo-1.game=limbo-auto", "preset.limbo-1.multiplier=1.2346"])
    assert f"Preset limbo-1: {SCALE}" in _out(capsys)


def test_a_dice_lane_keeps_its_four_decimal_payout(monkeypatch, tmp_path):
    path = _config(monkeypatch, tmp_path, {**BASE, "lanes": _lanes()})
    wb.cmd_config_set(["lane8.multiplier=1.2346"])
    assert json.load(open(path))["lanes"]["items"]["8"]["overrides"]["multiplier"] == 1.2346


def test_a_two_decimal_limbo_payout_is_saved(monkeypatch, tmp_path):
    path = _config(monkeypatch, tmp_path,
                   {**BASE, "lanes": _lanes({12: {"game": "limbo-auto", "multiplier": 1.2346}})})
    wb.cmd_config_set(["lane12.multiplier=1.23"])
    assert json.load(open(path))["lanes"]["items"]["12"]["overrides"]["multiplier"] == 1.23


def test_a_saved_limbo_payout_with_four_decimals_refuses_to_start(monkeypatch, tmp_path, capsys):
    _config(monkeypatch, tmp_path, {**LIMBO, "multiplier": 1.2346})
    assert wb.load_config()
    with pytest.raises(SystemExit) as e:
        wb._exit_on_session_rule_errors(exit_code=0)
    assert e.value.code == 0
    assert SCALE in _out(capsys)
