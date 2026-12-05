"""Test environment for the wolfbet suite: the bench marker, its opt-in and a private key vault."""

import sys

import pytest


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "bench: slow performance measurement, runs only with -m bench")


def pytest_collection_modifyitems(config, items):
    """Benchmarks take minutes, so they run only when `-m` asks for them."""
    if "bench" in (config.getoption("-m") or ""):
        return
    skip = pytest.mark.skip(reason="benchmark: run with -m bench")
    for item in items:
        if "bench" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def isolated_vault(tmp_path, monkeypatch):
    """Every test gets its own key vault under its temp dir, never the real home."""
    monkeypatch.setenv("CASINO_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setenv("CASINO_VAULT_KEY_FILE", str(tmp_path / "agent" / "vault.key"))


@pytest.fixture(autouse=True)
def isolated_seed_ledger(tmp_path_factory, monkeypatch):
    """Every test gets its own seed ledger and session gate, never the ones live lanes share."""
    monkeypatch.setenv("WOLFBET_SEED_LEDGER", str(tmp_path_factory.mktemp("seed") / "ledger.json"))


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    """No test reads or writes the real home config or presets file: a test that needs a config
    points CONFIG_PATH at its own file."""
    wb = sys.modules.get("wolfbet")
    if wb is not None:
        monkeypatch.setattr(wb, "CONFIG_PATH", str(tmp_path / "home-config.json"))
        monkeypatch.setattr(wb, "PRESET_PATH", str(tmp_path / "home-presets.json"))
