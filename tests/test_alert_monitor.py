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
# Trade plan in the zone alert (the plan itself: tests/test_trade_plan.py)
# ---------------------------------------------------------------------------

def test_zone_alert_is_sent_with_its_trade_plan(config_path, monkeypatch):
    zone = {"category": "demand", "zone_type": "DBR", "proximal": 500.0,
            "distal": 490.0, "odd_score": 7.0, "is_tradeable": True,
            "entry_recommendation": "Entry Type 1 (aggressive)"}

    class _FakeAnalyser:
        def analyse(self, symbol, hist, use_fibonacci=False):
            return {"current_price": 502.0, "trend": "UP", "atr14": 12.0,
                    "demand_zones": [zone], "supply_zones": [],
                    "nearest_demand": zone, "nearest_supply": None}

    messages: list[str] = []
    monkeypatch.setattr(alert_monitor, "DemandSupplyAnalysis", _FakeAnalyser)
    monkeypatch.setattr(
        alert_monitor, "fetch_for_trading_type",
        lambda *a, **k: (pd.DataFrame({"Close": [1.0]}),
                         {"used_interval": "1d", "used_period": "1y"}))
    monkeypatch.setattr(
        alert_monitor, "send_to_all_recipients",
        lambda token, recipients, msg: messages.append(msg) or {"sent": ["me"]})

    assert alert_monitor._run_cycle({
        "telegram": {"bot_token": "token", "recipients": [{"chat_id": "1"}]},
        "conditions": {"cooldown": "every_approach", "stocks_source": "custom",
                       "custom_stocks": ["AAA"]},
    }) == 1
    # buffer 0.1 x 12 = 1.20, so entry 501.20 and stop loss 488.80
    assert "Entry: ₹501.20" in messages[0]
    assert "Stop loss: ₹488.80" in messages[0]
    assert "Daily (1y of bars)" in messages[0]


# ---------------------------------------------------------------------------
# Alert history clean-up
# ---------------------------------------------------------------------------

def _seed_history(history):
    alert_settings.save_alert_config({
        "enabled": True,
        "telegram": {"bot_token": "t", "recipients": [{"chat_id": "1"}]},
        "alert_history": history,
        "gap_registry": [{"symbol": "AAA"}],
    })


def test_clear_removes_past_zone_alerts_and_nothing_else(config_path):
    today = dt.date.today()
    yesterday = (today - dt.timedelta(days=1)).isoformat()
    _seed_history({
        f"RELIANCE_1200.5_{yesterday}": "2026-01-01T10:00:00",     # past dated
        f"M&M_990.0_{today.isoformat()}": "2026-01-01T10:00:00",   # today dated
        "TCS_3100.0": f"{yesterday}T10:00:00",                     # past undated
        "INFY_1500.0": f"{today.isoformat()}T10:00:00",            # today undated
        "gapscan_2026-10-02": "done",                              # gap guard
        "gapsig_NYKAA_2026-10-05": "stop_loss_hit",                # gap signal
        "gaptouch_NYKAA_2026-10-05_stop_loss": "2026-10-06T10:00", # gap touch
        "somekey": "unknown",                                      # unrecognised
    })

    removed = alert_settings.clear_old_zone_alerts(today)

    assert removed == 2
    kept = alert_settings.load_alert_config()["alert_history"]
    assert f"M&M_990.0_{today.isoformat()}" in kept       # today's cooldown kept
    assert "INFY_1500.0" in kept
    assert {"gapscan_2026-10-02", "gapsig_NYKAA_2026-10-05",
            "gaptouch_NYKAA_2026-10-05_stop_loss", "somekey"} <= set(kept)
    assert f"RELIANCE_1200.5_{yesterday}" not in kept
    assert "TCS_3100.0" not in kept
    # gap registry untouched
    assert alert_settings.load_alert_config()["gap_registry"] == [{"symbol": "AAA"}]


def test_retention_boundary_keeps_exactly_ten_days_removes_eleven(config_path):
    today = dt.date.today()
    ten = (today - dt.timedelta(days=alert_settings.ZONE_ALERT_RETENTION_DAYS))
    eleven = (today - dt.timedelta(days=alert_settings.ZONE_ALERT_RETENTION_DAYS + 1))
    _seed_history({
        f"AAA_100.0_{ten.isoformat()}": "x",
        f"BBB_100.0_{eleven.isoformat()}": "x",
    })

    removed = alert_settings.clear_old_zone_alerts(ten)   # the monitor's cutoff

    assert removed == 1
    kept = alert_settings.load_alert_config()["alert_history"]
    assert f"AAA_100.0_{ten.isoformat()}" in kept          # exactly 10 days: kept
    assert f"BBB_100.0_{eleven.isoformat()}" not in kept   # 11 days: removed


def test_concurrent_write_between_read_and_save_survives(config_path, monkeypatch):
    today = dt.date.today()
    old_key = f"OLD_100.0_{(today - dt.timedelta(days=5)).isoformat()}"
    new_key = f"FRESH_200.0_{today.isoformat()}"
    _seed_history({old_key: "x"})

    real_load = alert_settings.load_alert_config
    injected = []

    def load_then_other_writer_appears():
        cfg = real_load()
        if not injected:
            injected.append(1)
            # Another process writes between this read and the save.
            other = real_load()
            other["alert_history"][new_key] = "concurrent"
            alert_settings.save_alert_config(other)
        return cfg

    monkeypatch.setattr(alert_settings, "load_alert_config",
                        load_then_other_writer_appears)

    removed = alert_settings.clear_old_zone_alerts(today)

    assert removed == 1
    kept = real_load()["alert_history"]
    assert new_key in kept            # the concurrent addition was not lost
    assert old_key not in kept


def test_nothing_to_remove_returns_zero_and_leaves_file_alone(config_path):
    today = dt.date.today()
    _seed_history({f"AAA_100.0_{today.isoformat()}": "x",
                   "gapscan_2026-10-02": "done"})
    before = config_path.read_text(encoding="utf-8")

    assert alert_settings.clear_old_zone_alerts(today) == 0
    assert config_path.read_text(encoding="utf-8") == before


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
