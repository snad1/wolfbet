"""--config-schema names every field and every coded choice for the dashboard's Config page.

Run: APP_ENV=testing pytest wolfbet/tests/test_phase20_config_layout.py -q
"""

import os
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_WOLFBET_DIR = os.path.dirname(_HERE)
if _WOLFBET_DIR not in sys.path:
    sys.path.insert(0, _WOLFBET_DIR)

os.environ.setdefault("APP_ENV", "testing")

import wolfbet as wb  # noqa: E402
from core.games import GAME_LABELS  # noqa: E402
from core.strategy import STRATEGIES  # noqa: E402


@pytest.fixture
def schema(monkeypatch, tmp_path):
    monkeypatch.setattr(wb, "CONFIG_PATH", str(tmp_path / "config.json"))
    return {k["key"]: k for k in wb._config_schema_data()["keys"]}


def test_every_settable_key_has_one_place_and_a_title():
    placed = [key for _, fields in wb._CONFIG_LAYOUT for key, _ in fields]
    assert sorted(placed) == sorted(wb._TWEAK_PARAMS)
    titles = [title for _, fields in wb._CONFIG_LAYOUT for _, title in fields]
    assert all(t.strip() and "_" not in t for t in titles)


def test_keys_come_in_section_order_with_their_title_and_group(schema):
    keys = list(schema.values())
    expected = [(g, k, t) for g, fields in wb._CONFIG_LAYOUT for k, t in fields]
    assert [(k["group"], k["key"], k["title"]) for k in keys] == expected
    assert keys[0]["key"] == "strategy_key" and keys[0]["title"] == "Strategy"


def test_the_strategy_reads_by_name_and_still_saves_its_number(schema):
    entry = schema["strategy_key"]
    assert list(entry["choices"]) == sorted(STRATEGIES)
    assert entry["choice_labels"]["2"] == "Martingale (2)"
    assert entry["choice_labels"]["7"] == "Delay Martingale (7)"
    assert entry["choice_labels"] == {k: f"{STRATEGIES[k][0]} ({k})" for k in STRATEGIES}
    assert wb._parse_config_set_pairs(["strategy_key=2"]) == {"strategy_key": "2"}


@pytest.mark.parametrize("key", ["hybrid_recover_strategy", "hybrid_press_strategy"])
def test_the_switching_strategies_read_by_name(schema, key):
    labels = schema[key]["choice_labels"]
    assert set(labels) == set(schema[key]["choices"]) == {str(n) for n in range(1, 8)}
    assert labels["1"] == "Flat Bet (1)"


def test_games_read_by_name_and_other_choices_need_no_labels(schema):
    assert schema["game"]["choice_labels"] == {k: GAME_LABELS[k] for k in schema["game"]["choices"]}
    for key in ("currency", "rule", "db_write_mode", "profit_increment_scope"):
        assert "choice_labels" not in schema[key]


def test_no_help_still_points_at_a_bare_key_range(schema):
    for key in ("strategy_key", "hybrid_recover_strategy", "hybrid_press_strategy"):
        assert "(1-" not in schema[key]["help"]
    for key in ("streak_delay_loss", "streak_delay_win", "streak_delay_bets", "streakbet_loss"):
        assert "off" in schema[key]["help"]
