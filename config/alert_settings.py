"""Telegram alert configuration — read/write config/alert_config.json.

This file is shared between the Streamlit app and the standalone alert
monitor, so the two rules below are load-bearing:

- Writes are ATOMIC (temp file in the same folder, then os.replace), so a
  reader can never see a half-written file.
- A failed read NEVER rewrites the file. The old behaviour saved defaults
  over whatever was on disk, which disabled alerts and erased the bot token
  whenever a read went wrong.
"""

import copy
import json
import os
import re
import time
from datetime import date, datetime
from typing import Any

from utils.logger import get_logger

logger = get_logger(__name__)

_CONFIG_PATH = os.path.join(os.path.dirname(__file__), "alert_config.json")

_READ_ATTEMPTS = 3
_READ_RETRY_SEC = 0.2

# Cooldown modes as stored under conditions.cooldown. Settings saves them and
# the Alerts page reads them back, so both import the spelling from here: the
# "Clear past alerts" warning once tested for a value Settings never wrote.
COOLDOWN_PER_DAY = "once_per_zone_per_day"
COOLDOWN_EVERY_APPROACH = "every_approach"
COOLDOWN_EVER = "once_per_zone_ever"

_DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "telegram": {
        "bot_token": "",
        "recipients": [],
    },
    "conditions": {
        "stocks_source": "watchlist",
        "custom_stocks": [],
        "proximity_pct": 1.0,
        "min_score": 6,
        "zone_type": "both",
        "cooldown": COOLDOWN_PER_DAY,
        # Gap-Up Continuation alerts (Signals V1.1). Nested keys are NOT
        # back-filled into older config files — readers must default to True
        # when the key is absent (gap_alerts.gap_alerts_enabled does).
        "gap_alerts": True,
    },
    "alert_history": {},
    # Active gap signals the intraday touch pass watches; rebuilt by every
    # EOD pass. [{symbol, signal_date, status, entry_price, stop, target}]
    "gap_registry": [],
}


def load_alert_config() -> dict[str, Any]:
    """Load alert config from disk, creating from defaults only when missing.

    A read that fails (unreadable file, parse error) is retried briefly and
    then falls back to IN-MEMORY defaults for this call only — the file on
    disk is left exactly as it is, so a transient failure can never disable
    alerts or erase the bot token.
    """
    if not os.path.exists(_CONFIG_PATH):
        save_alert_config(_DEFAULTS)
        return copy.deepcopy(_DEFAULTS)
    last_exc: Exception | None = None
    for attempt in range(_READ_ATTEMPTS):
        try:
            with open(_CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            # Back-fill any missing top-level keys from defaults so older
            # config files don't break when new fields are added.
            for key, default_val in _DEFAULTS.items():
                cfg.setdefault(key, copy.deepcopy(default_val))
            return cfg
        except (json.JSONDecodeError, OSError) as exc:
            last_exc = exc
            if attempt < _READ_ATTEMPTS - 1:
                time.sleep(_READ_RETRY_SEC)
    logger.error(
        "Could not read alert config after %d attempts (%s) — using "
        "in-memory defaults for this call; the file on disk is untouched.",
        _READ_ATTEMPTS, last_exc)
    return copy.deepcopy(_DEFAULTS)


# ----------------------------------------------------------- history clean-up
# Zone alert records older than this are deleted by the monitor's automatic
# tidy-up (at start and once per day). Gap-Up state is never touched.
ZONE_ALERT_RETENTION_DAYS = 10

_ZONE_KEY_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# Everything gap_alerts writes into alert_history starts with one of these.
_GAP_PREFIXES = ("gapscan_", "gapsig_", "gaptouch_")


def _zone_record_date(key: str, value: Any) -> date | None:
    """The record date of a zone alert history entry, or None.

    None means "not recognisably a zone alert record" — gap state, or any
    key this code does not understand — and such entries are never pruned.
    Zone keys are SYMBOL_PROXIMAL_DATE (cooldown once_per_zone_per_day;
    the embedded date is the record date — the same local-date basis
    alert_monitor._check_cooldown builds the key with, so "today" always
    means the same day in both places) or SYMBOL_PROXIMAL (once per zone;
    the record date comes from the stored ISO timestamp). The proximal
    segment must parse as a float — that is what separates a zone key from
    anything else, since NSE symbols never parse as numbers.
    """
    key = str(key)
    if key.startswith(_GAP_PREFIXES):
        return None
    parts = key.split("_")
    if len(parts) >= 3 and _ZONE_KEY_DATE.match(parts[-1]):
        try:
            float(parts[-2])
            return date.fromisoformat(parts[-1])
        except ValueError:
            return None
    if len(parts) >= 2:
        try:
            float(parts[-1])
            return datetime.fromisoformat(str(value)).date()
        except ValueError:
            return None
    return None


def prune_zone_alert_history(
    history: dict[str, Any], cutoff: date,
) -> tuple[dict[str, Any], int]:
    """A copy of *history* without zone alert records dated before *cutoff*.

    Pure: the input is not modified. Returns (pruned_history, removed_count).
    Entries dated exactly *cutoff* are KEPT — a cutoff of today keeps today's
    cooldown memory intact, so the monitor cannot re-send today's alerts.
    """
    kept: dict[str, Any] = {}
    removed = 0
    for key, value in history.items():
        record_date = _zone_record_date(key, value)
        if record_date is not None and record_date < cutoff:
            removed += 1
            continue
        kept[key] = value
    return kept, removed


def clear_old_zone_alerts(cutoff: date) -> int:
    """Delete zone alert records older than *cutoff* from the file on disk.

    Returns how many were removed; 0 means the file was not rewritten.
    The doomed keys are decided from one read, then the file is RE-read and
    only those keys are deleted from the fresh copy before saving — so a
    concurrent writer's additions between read and save survive, the same
    merge discipline the monitor uses.
    """
    history = load_alert_config().get("alert_history") or {}
    doomed = [key for key, value in history.items()
              if (d := _zone_record_date(key, value)) is not None and d < cutoff]
    if not doomed:
        return 0
    cfg = load_alert_config()
    fresh = dict(cfg.get("alert_history") or {})
    removed = 0
    for key in doomed:
        if key in fresh:
            del fresh[key]
            removed += 1
    if removed:
        cfg["alert_history"] = fresh
        save_alert_config(cfg)
    return removed


def save_alert_config(cfg: dict[str, Any]) -> None:
    """Persist alert config atomically (temp file + replace, same folder)."""
    tmp_path = _CONFIG_PATH + ".tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
        os.replace(tmp_path, _CONFIG_PATH)
    except OSError as exc:
        logger.error("Failed to write alert config: %s", exc)
