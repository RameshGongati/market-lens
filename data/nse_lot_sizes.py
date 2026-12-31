"""NSE's official F&O market lots: the lot size per symbol, per expiry month.

Lot sizes are NOT in the option chain (see ``data/nse_options.py``) and they
differ by expiry month while a revision is rolling in: NSE revised many
stocks from the January 2027 expiry, so INFY traded 400 a lot for December
2026 and 500 a lot for January on the same day. A position size built on
the wrong month's lot is wrong by that ratio, so this module never guesses:
a symbol or a month the file does not carry has NO lot size.

Source (verified 2026-12-31 through the app's own NSE session):
``https://nsearchives.<resolved host>/content/fo/fo_mktlots.csv``

- Plain CSV, every cell padded with spaces. Row 1 is the header
  ``UNDERLYING, SYMBOL, JAN-27, FEB-27, MAR-27, JUN-27, ...``.
- An index block comes first (NIFTY, BANKNIFTY, ...). A second header row,
  ``Derivatives on Individual Securities, Symbol, JAN-27, FEB-27, MAR-27``,
  starts the stock block. Stocks fill the three near months only.
- A blank cell is real information: the stock has no contract that month
  (GODFRYPHLP listed JAN-27 only on the day this was written). It is read
  as "no lot size", never filled from a neighbouring month.
- The file is keyed by MONTH (``JAN-27``), not by expiry date. NSE stock
  options are monthly, so an expiry's month names its column.
- NSE replaced the file on the night of the December expiry (Last-Modified
  29 Dec 2026 18:12 GMT): the expired month's column is dropped then. The
  F&O bhavcopy's ``NewBrdLotQty`` column agreed with it contract by contract.

Fetching is an EXPLICIT user action (the "Load options" button), never a
side effect of opening a page; ``cache_only=True`` reads the disk cache and
touches no network. A fetched table is kept on disk for one calendar day.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import re
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from utils.logger import get_logger
from utils.market_hours import get_current_ist_time

logger = get_logger(__name__)

# Module-level so tests can redirect it to tmp_path. A fixture written into
# the real cache would be served back as NSE's own lot sizes (Gotcha 19).
_DISK_CACHE = Path.home() / ".market-lens" / "lot_sizes"
_CACHE_NAME = "fo_mktlots.json"

# Path of the file on NSE's archive host. The host itself is derived from the
# one the homepage resolved to (``www.nseindia.in`` -> ``nsearchives.nseindia.in``).
_LOTS_PATH = "/content/fo/fo_mktlots.csv"

# Whole-call budget (session warm-up + the file) and the per-request budget.
_TIMEOUT_SEC = 20
_REQUEST_TIMEOUT_SEC = 8

# Guard: the real file carries about 230 symbols. A response with far fewer is
# an error page or a truncated download and is never cached or used.
_MIN_PLAUSIBLE_SYMBOLS = 100

_MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN",
           "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")
_MONTH_LABEL = re.compile(r"^(%s)-\d{2}$" % "|".join(_MONTHS))

# First cell of the header row that starts the stock block.
_STOCK_BLOCK = "individual securities"


def month_label(expiry: dt.date) -> str:
    """The file's column name for an expiry date: 25 Jan 2027 -> ``JAN-27``."""
    return f"{_MONTHS[expiry.month - 1]}-{expiry.year % 100:02d}"


def clean_symbol(symbol: str) -> str:
    """The NSE ticker as the file spells it: upper case, no ``.NS`` suffix."""
    return str(symbol or "").upper().replace(".NS", "").strip()


def parse_market_lots(text: str) -> dict[str, Any]:
    """Parse the market-lots CSV into ``{"lots": ..., "kinds": ...}``.

    ``lots[symbol][month]`` is the lot size, e.g. ``lots["INFY"]["JAN-27"]``
    is 500. ``kinds[symbol]`` is ``"index"`` or ``"stock"``, by the block the
    row sits in. Blank and non-numeric cells are left out, so a month a
    symbol does not trade simply has no entry.
    """
    lots: dict[str, dict[str, int]] = {}
    kinds: dict[str, str] = {}
    columns: list[str] = []          # month label per column, "" when none
    kind = "index"
    for raw in csv.reader(io.StringIO(text)):
        row = [cell.strip() for cell in raw]
        if len(row) < 3 or not row[1]:
            continue
        if row[1].upper() == "SYMBOL":
            # A header row. The second one starts the stock block and names
            # its own (shorter) list of months.
            labels = [cell.upper() for cell in row[2:]]
            columns = [c if _MONTH_LABEL.match(c) else "" for c in labels]
            if _STOCK_BLOCK in row[0].lower():
                kind = "stock"
            continue
        symbol = row[1].upper()
        months = {
            label: int(cell)
            for label, cell in zip(columns, row[2:])
            if label and cell.isdigit() and int(cell) > 0
        }
        if months:
            lots[symbol] = months
            kinds[symbol] = kind
    return {"lots": lots, "kinds": kinds}


def _archive_base(base_url: str) -> str:
    """NSE's archive host for the API host the homepage resolved to."""
    parts = urlsplit(base_url)
    host = parts.netloc[4:] if parts.netloc.startswith("www.") else parts.netloc
    return f"{parts.scheme}://nsearchives.{host}"


def _failed(error: str) -> dict[str, Any]:
    return {"ok": False, "error": error, "lots": {}, "kinds": {},
            "fetched_on": "", "source": "", "last_modified": ""}


def fetch_market_lots(timeout: int = _TIMEOUT_SEC) -> dict[str, Any]:
    """Download and parse NSE's market-lots file. Never raises.

    Goes through the app's own NSE session, on a worker thread with a hard
    timeout because NSE hosts can stall. A response that does not look like
    the real file (too few symbols) is reported as a failure.
    """
    def _call() -> dict[str, Any]:
        from data.nse_indices import create_nse_session

        session, base_url = create_nse_session(
            timeout=_REQUEST_TIMEOUT_SEC, attempts=1)
        url = _archive_base(base_url) + _LOTS_PATH
        resp = session.get(url, timeout=_REQUEST_TIMEOUT_SEC)
        resp.raise_for_status()
        table = parse_market_lots(resp.text)
        if len(table["lots"]) < _MIN_PLAUSIBLE_SYMBOLS:
            raise ValueError(
                f"only {len(table['lots'])} symbols parsed from the lots file")
        return {
            "ok": True, "error": "", **table,
            "fetched_on": get_current_ist_time().date().isoformat(),
            "source": url,
            "last_modified": resp.headers.get("Last-Modified", ""),
        }

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(_call).result(timeout=timeout)
    except FuturesTimeout:
        logger.warning("NSE market-lots fetch timed out")
        return _failed(f"NSE did not respond within {timeout}s")
    except Exception as exc:  # noqa: BLE001 - a failed fetch must degrade, not crash
        logger.warning("NSE market-lots fetch failed: %s", exc)
        return _failed(str(exc))


def _cache_path() -> Path:
    return _DISK_CACHE / _CACHE_NAME


def _read_cache(today: dt.date) -> dict[str, Any] | None:
    """Today's cached table, or None when absent, stale or unreadable."""
    try:
        table = json.loads(_cache_path().read_text(encoding="utf-8"))
        if table.get("ok") and table.get("fetched_on") == today.isoformat():
            return table
    except Exception:  # noqa: BLE001 - a bad cache file is the same as none
        pass
    return None


def _write_cache(table: dict[str, Any]) -> None:
    """Save a fetched table. Failing to cache is never fatal."""
    try:
        _DISK_CACHE.mkdir(parents=True, exist_ok=True)
        # Write then rename, so a crash mid-write cannot leave half a file.
        tmp = _cache_path().with_suffix(".tmp")
        tmp.write_text(json.dumps(table), encoding="utf-8")
        tmp.replace(_cache_path())
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not cache NSE market lots: %s", exc)


def load_lot_sizes(cache_only: bool = False,
                   today: dt.date | None = None) -> dict[str, Any]:
    """The market-lots table: today's disk cache, else a fresh download.

    The cache is good for one calendar day (IST), because NSE replaces the
    file on expiry night. With ``cache_only=True`` nothing is fetched: a
    missing or stale cache returns ``ok=False``, which a page uses to decide
    what to draw without touching the network on load.
    """
    today = today or get_current_ist_time().date()
    cached = _read_cache(today)
    if cached is not None:
        return cached
    if cache_only:
        return _failed("Lot sizes are not loaded yet.")
    table = fetch_market_lots()
    if table["ok"]:
        _write_cache(table)
    return table


def lot_size_for(table: dict[str, Any], symbol: str,
                 expiry: dt.date) -> int | None:
    """Lot size for *symbol* in the month of *expiry*, or None when unknown.

    None covers a table that failed to load, a symbol NSE does not list and a
    month the symbol has no contract in. It is never filled from another
    month: the months differ exactly when it matters.
    """
    if not table or not table.get("ok"):
        return None
    months = table.get("lots", {}).get(clean_symbol(symbol)) or {}
    size = months.get(month_label(expiry))
    return int(size) if size else None


def has_listed_options(table: dict[str, Any], symbol: str) -> bool | None:
    """True when NSE lists stock derivatives on *symbol*.

    False for a symbol missing from the file and for an index (index options
    are a different product, not sized here). None when the table itself is
    unavailable, so "unknown" is never reported as "none".
    """
    if not table or not table.get("ok"):
        return None
    return table.get("kinds", {}).get(clean_symbol(symbol)) == "stock"
