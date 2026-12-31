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
import time
from typing import Any

from utils.logger import get_logger

logger = get_logger(__name__)

_CONFIG_PATH = os.path.join(os.path.dirname(__file__), "alert_config.json")

_READ_ATTEMPTS = 3
_READ_RETRY_SEC = 0.2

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
        "cooldown": "once_per_zone_per_day",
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


def save_alert_config(cfg: dict[str, Any]) -> None:
    """Persist alert config atomically (temp file + replace, same folder)."""
    tmp_path = _CONFIG_PATH + ".tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
        os.replace(tmp_path, _CONFIG_PATH)
    except OSError as exc:
        logger.error("Failed to write alert config: %s", exc)
