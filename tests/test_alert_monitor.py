"""Alert monitor reliability: settings-file safety, stale-overwrite fix,
quiet duplicate start, and 2026/2027 NSE holiday coverage.

The config path is always redirected to tmp_path — no test touches the real
config/alert_config.json.
"""
from __future__ import annotations

import datetime as dt
import json

import pandas as pd
import pytest
import pytz

import alert_monitor
from config import alert_settings
from utils.market_hours import has_holidays_for_year, is_trading_day

_IST = pytz.timezone("Asia/Kolkata")


@pytest.fixture
def config_path(tmp_path, monkeypatch):
    """Redirect the shared alert config to a temp file."""
    path = tmp_path / "alert_config.json"
    monkeypatch.setattr(alert_settings, "_CONFIG_PATH", str(path))
    monkeypatch.setattr(alert_settings.time, "sleep", lambda _s: None)
    return path


# ---------------------------------------------------------------------------
# Settings file safety (config/alert_settings.py)
# ---------------------------------------------------------------------------

def test_save_is_atomic_and_leaves_no_temp_file(config_path):
    alert_settings.save_alert_config({"enabled": True, "telegram": {"bot_token": "t"}})

    on_disk = json.loads(config_path.read_text(encoding="utf-8"))
    assert on_disk["enabled"] is True
    assert not config_path.with_suffix(".json.tmp").exists()
    assert not (config_path.parent / (config_path.name + ".tmp")).exists()


def test_failed_read_returns_defaults_and_never_rewrites_the_file(config_path):
    corrupt = '{"enabled": true, "telegram": {"bot_token": "SECRET", '  # half-written
    config_path.write_text(corrupt, encoding="utf-8")

    cfg = alert_settings.load_alert_config()

    # In-memory defaults for this call only...
    assert cfg["enabled"] is False
    assert cfg["telegram"]["bot_token"] == ""
    # ...and the file on disk is byte-for-byte untouched (the old behaviour
    # reset it to defaults, disabling alerts and erasing the bot token).
    assert config_path.read_text(encoding="utf-8") == corrupt


def test_defaults_returned_on_failure_are_a_private_copy(config_path):
    config_path.write_text("not json at all", encoding="utf-8")

    cfg = alert_settings.load_alert_config()
    cfg["telegram"]["bot_token"] = "mutated"
    cfg["alert_history"]["k"] = "v"

    assert alert_settings._DEFAULTS["telegram"]["bot_token"] == ""
    assert alert_settings._DEFAULTS["alert_history"] == {}


def test_read_is_retried_before_falling_back(config_path, monkeypatch):
    config_path.write_text("bad", encoding="utf-8")
    attempts = []

    real_open = open

    def flaky_open(path, *args, **kwargs):
        if str(path) == str(config_path):
            attempts.append(1)
            if len(attempts) == 1:
                raise OSError("sharing violation")
            # Second attempt: the writer has finished.
            config_path.write_text('{"enabled": true}', encoding="utf-8")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", flaky_open)

    cfg = alert_settings.load_alert_config()

    assert cfg["enabled"] is True
    assert len(attempts) == 2


# ---------------------------------------------------------------------------
# No stale overwrites: a settings change made during a cycle survives it
# ---------------------------------------------------------------------------

def test_settings_change_during_cycle_survives_and_history_is_saved(
        config_path, monkeypatch):
    alert_settings.save_alert_config({
        "enabled": True,
        "telegram": {"bot_token": "token", "recipients": [{"chat_id": "1"}]},
        "conditions": {"proximity_pct": 1.0, "min_score": 6,
                       "zone_type": "both", "cooldown": "once_per_zone",
                       "stocks_source": "custom", "custom_stocks": ["AAA"]},
        "alert_history": {},
    })
    config = alert_settings.load_alert_config()

    class _FakeAnalyser:
        def analyse(self, symbol, hist, use_fibonacci=False):
            return {"current_price": 100.0, "trend": "Uptrend",
                    "nearest_demand": {"proximal": 99.5, "odd_score": 7.0},
                    "nearest_supply": None}

    class _FakeDS:
        def switch_source(self, name):
            pass

        def get_history(self, *a, **k):  # pragma: no cover — not reached
            return pd.DataFrame()

    def fake_send(bot_token, recipients, msg):
        # The app saves a settings change WHILE the cycle is running.
        app_cfg = alert_settings.load_alert_config()
        app_cfg["conditions"]["min_score"] = 9
        alert_settings.save_alert_config(app_cfg)
        return {"sent": True, "failed": []}

    monkeypatch.setattr(alert_monitor, "DataSourceManager", _FakeDS)
    monkeypatch.setattr(alert_monitor, "DemandSupplyAnalysis", _FakeAnalyser)
    monkeypatch.setattr(alert_monitor, "fetch_for_trading_type",
                        lambda *a, **k: (pd.DataFrame({"Close": [1.0]}), None))
    monkeypatch.setattr(alert_monitor, "format_zone_alert",
                        lambda *a, **k: "msg")
    monkeypatch.setattr(alert_monitor, "send_to_all_recipients", fake_send)

    sent = alert_monitor._run_cycle(config)
    assert sent == 1

    on_disk = alert_settings.load_alert_config()
    # The mid-cycle settings change survived the end of the cycle...
    assert on_disk["conditions"]["min_score"] == 9
    # ...and the alert sent during the cycle is still in the history.
    assert any(key.startswith("AAA_99.5") for key in on_disk["alert_history"])


# ---------------------------------------------------------------------------
# Quiet duplicate start
# ---------------------------------------------------------------------------

def test_duplicate_start_exits_without_logging(monkeypatch, capsys):
    monkeypatch.setattr(alert_monitor, "_acquire_single_instance_lock",
                        lambda: None)

    alert_monitor.main()

    out = capsys.readouterr()
    assert out.out == "" and out.err == ""


# ---------------------------------------------------------------------------
# Holidays (verified against NSE's /api/holiday-master, 2026-12-31)
# ---------------------------------------------------------------------------

def test_2026_holidays_are_not_trading_days():
    # Christmas 2026 — the day eight stale alerts actually went out.
    assert is_trading_day(_IST.localize(dt.datetime(2026, 12, 25, 10, 0))) is False
    # Republic Day 2026 (Monday) and Holi 2027 (Monday).
    assert is_trading_day(_IST.localize(dt.datetime(2026, 1, 26, 10, 0))) is False
    assert is_trading_day(_IST.localize(dt.datetime(2027, 3, 22, 10, 0))) is False
    # An ordinary weekday stays a trading day.
    assert is_trading_day(_IST.localize(dt.datetime(2026, 12, 31, 10, 0))) is True


def test_holiday_coverage_check():
    assert has_holidays_for_year(2026) is True
    assert has_holidays_for_year(2027) is True
    assert has_holidays_for_year(2031) is False
