"""NSE's "securities in ban period" list: F&O stocks closed to new positions.

A stock whose open interest crosses 95% of its market-wide position limit is
put in the F&O ban: until it comes out, positions in it may only be reduced.
NSE publishes the list for ONE trade date at a time.

Source (verified 2027-01-01 through the app's own NSE session):
``https://nsearchives.<resolved host>/content/fo/fo_secban.csv`` (the current
list) and ``.../archives/fo/sec_ban/fo_secban_DDMMYYYY.csv`` (one per trade
date, the same text).

- Plain text, not really a CSV. Line 1 names the trade date:
  ``Securities in Ban For Trade Date 04-JAN-2027:``. Then one line per stock,
  ``1,SAIL`` / ``2,KAYNES``: a serial number and the symbol.
- An empty list is said in words on line 1 and has no other line:
  ``Securities in Ban For Trade Date 17-NOV-2026: NIL``.
- NSE replaces the current file on the evening BEFORE the date it names,
  after that day's close: between 17:39 and 23:50 IST over the 34 files
  checked (trade dates 16 Nov 2026 to 4 Jan 2027). On Fri 1 Jan 2027 it was
  replaced at 21:25 IST with the list for Mon 4 Jan. Until then it still
  names the session that has just ended.
- A dated file that does not exist answers 404 with an HTML page.

Three answers, never a fourth: ``IN_BAN``, ``NOT_IN_BAN``, ``NOT_CHECKED``.
Anything short of a valid list for the right date is ``NOT_CHECKED``: a
missing, old, unreadable or odd-looking file must never read as "not in
ban". A stock is "not in ban" only when a valid, current list leaves it out
(which includes a valid list that says NIL).

**No network on page load.** Pages call ``current_ban_list()``, which reads
the disk cache and nothing else. ``refresh_ban_list()`` is the only fetch
and is called from three places: when a scan runs, when "Load options" is
pressed, and once per alert-monitor cycle. It does nothing when the cached
list is already the one wanted.

**Never stored with a scan.** The ban belongs to a date, so it is looked up
when a page is drawn or an alert is written. Nothing here is written to an
analysis result or to the saved scan: a scan reopened next week shows next
week's ban, or "not checked".
"""

from __future__ import annotations

import datetime as dt
import json
import re
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from pathlib import Path
from typing import Any

from data.nse_lot_sizes import (
    _archive_base,
    clean_symbol,
    has_listed_options,
    load_lot_sizes,
)
from utils.logger import get_logger
from utils.market_hours import (
    get_current_ist_time,
    is_after_close,
    is_trading_day,
    next_trading_day,
)

logger = get_logger(__name__)

# The three answers.
IN_BAN = "in_ban"
NOT_IN_BAN = "not_in_ban"
NOT_CHECKED = "not_checked"

# Words shown on the pages and in the Telegram alert (one copy).
BAN_TAG = "BAN"
BAN_RULE = ("new option positions are not allowed. You can only reduce "
            "existing ones.")
NOT_CHECKED_TEXT = "F&O ban list not checked"

# Module-level so tests can redirect it to tmp_path. A fixture written into
# the real cache would be served back as NSE's own ban list (Gotcha 19).
_DISK_CACHE = Path.home() / ".market-lens" / "fno_ban"
_CACHE_NAME = "fo_secban.json"

# Paths on NSE's archive host (the host itself is resolved, see _archive_base).
_CURRENT_PATH = "/content/fo/fo_secban.csv"
_DATED_PATH = "/archives/fo/sec_ban/fo_secban_{day:%d%m%Y}.csv"

# Whole-call budget (session warm-up + the files) and the per-request budget.
# Short: a scan and the alert monitor wait on this.
_TIMEOUT_SEC = 12
_REQUEST_TIMEOUT_SEC = 6

# After the close the cached list for today's session is still usable, but
# tomorrow's is the one wanted and NSE publishes it any time that evening.
# Ask again at most this often, so an evening of scans is not an evening of
# requests for a file that is not out yet.
_RECHECK_MINUTES = 30

# Guard: the ban list has never been long. Far more rows than this is not
# the ban file.
_MAX_PLAUSIBLE_SYMBOLS = 150

_MONTHS = {name: number for number, name in enumerate(
    ("JAN", "FEB", "MAR", "APR", "MAY", "JUN",
     "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"), start=1)}
_HEADER = re.compile(
    r"^Securities in Ban For Trade Date\s+(\d{1,2})-([A-Za-z]{3})-(\d{4})"
    r"\s*:\s*(NIL)?$", re.IGNORECASE)
_ROW = re.compile(r"^(\d+)\s*,\s*([A-Z0-9&_.\-]+)$")


# ------------------------------------------------------------------- parsing
def _unreadable(error: str) -> dict[str, Any]:
    return {"ok": False, "error": error, "trade_date": "", "symbols": []}


def parse_ban_list(text: str) -> dict[str, Any]:
    """Parse the ban file into ``{"ok", "error", "trade_date", "symbols"}``.

    ``trade_date`` is the date the FILE names (ISO text), never today's.
    Strict on purpose, because a wrong "not in ban" is the costly mistake:

    - line 1 must be the trade-date sentence with a real date;
    - every other line must be ``serial,SYMBOL`` with serials 1, 2, 3 ...;
    - ``NIL`` on line 1 with no other line is a valid EMPTY list;
    - no ``NIL`` and no stock lines is NOT an empty list, it is a cut-off
      file, and is refused.

    An HTML error page, a blank response or any other shape is ``ok=False``.
    """
    lines = [line.strip() for line in
             str(text or "").lstrip("\ufeff").splitlines() if line.strip()]
    if not lines:
        return _unreadable("the ban file was empty")
    header = _HEADER.match(lines[0])
    if not header:
        return _unreadable("the ban file does not start with its trade date")
    day, month, year, nil = header.groups()
    try:
        trade_date = dt.date(int(year), _MONTHS[month.upper()], int(day))
    except (KeyError, ValueError):
        return _unreadable(f"the ban file names no real date ({day}-{month}-{year})")

    symbols: list[str] = []
    for position, line in enumerate(lines[1:], start=1):
        row = _ROW.match(line.upper())
        if not row or int(row.group(1)) != position:
            return _unreadable(f"unexpected line in the ban file: {line[:40]!r}")
        symbols.append(row.group(2))
    if nil and symbols:
        return _unreadable("the ban file says NIL and then lists stocks")
    if not nil and not symbols:
        return _unreadable("the ban file lists no stock and does not say NIL")
    if len(symbols) > _MAX_PLAUSIBLE_SYMBOLS or len(set(symbols)) != len(symbols):
        return _unreadable("the ban file does not look like a ban list")
    return {"ok": True, "error": "", "trade_date": trade_date.isoformat(),
            "symbols": symbols}


# --------------------------------------------------------- which date applies
def _now(now: dt.datetime | None) -> dt.datetime:
    return now if now is not None else get_current_ist_time()


def acceptable_dates(now: dt.datetime | None = None) -> list[dt.date]:
    """Trade dates a list may name and still apply at *now*.

    - On a trading day: today's session, all day.
    - After the close: also the next trading day, which is the list NSE
      publishes that evening. It skips weekends and holidays, so on a Friday
      evening it is Monday, and the day before a holiday it is the day after.
    - On a weekend or a holiday: only the next trading day. The session
      before it is over and its list no longer applies.

    The most wanted date is LAST.
    """
    now = _now(now)
    today = now.date()
    dates: list[dt.date] = []
    trading = is_trading_day(now)
    if trading:
        dates.append(today)
    if not trading or is_after_close(now):
        dates.append(next_trading_day(today))
    return dates


def wanted_date(now: dt.datetime | None = None) -> dt.date:
    """The trade date a fresh fetch hopes to find: the last acceptable one."""
    return acceptable_dates(now)[-1]


def is_current(trade_date: Any, now: dt.datetime | None = None) -> bool:
    """Whether a list for *trade_date* applies at *now*."""
    day = _as_date(trade_date)
    return day is not None and day in acceptable_dates(now)


def _as_date(value: Any) -> dt.date | None:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------- cache
def _cache_path() -> Path:
    return _DISK_CACHE / _CACHE_NAME


def _read_cache() -> dict[str, Any] | None:
    """The cached list whatever its date, or None when absent or unreadable.

    The shape is checked, not trusted: a cache file that is not a list this
    module wrote is the same as no cache.
    """
    try:
        entry = json.loads(_cache_path().read_text(encoding="utf-8"))
        if (isinstance(entry, dict) and entry.get("ok") is True
                and _as_date(entry.get("trade_date")) is not None
                and isinstance(entry.get("symbols"), list)
                and all(isinstance(s, str) for s in entry["symbols"])):
            return entry
    except Exception:  # noqa: BLE001 - a bad cache file is the same as none
        pass
    return None


def _write_cache(entry: dict[str, Any]) -> None:
    """Save a fetched list. Failing to cache is never fatal."""
    try:
        _DISK_CACHE.mkdir(parents=True, exist_ok=True)
        # Write then rename, so a crash mid-write cannot leave half a file.
        tmp = _cache_path().with_suffix(".tmp")
        tmp.write_text(json.dumps(entry), encoding="utf-8")
        tmp.replace(_cache_path())
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not cache the NSE F&O ban list: %s", exc)


# --------------------------------------------------------------------- fetch
def _get(session: Any, url: str) -> dict[str, Any]:
    """Download and parse one ban file. A non-200 answer is unreadable."""
    resp = session.get(url, timeout=_REQUEST_TIMEOUT_SEC)
    if resp.status_code != 200:
        return _unreadable(f"NSE answered HTTP {resp.status_code}")
    parsed = parse_ban_list(resp.text)
    parsed["source"] = url
    parsed["last_modified"] = resp.headers.get("Last-Modified", "")
    return parsed


def fetch_ban_list(now: dt.datetime | None = None,
                   timeout: int = _TIMEOUT_SEC) -> dict[str, Any]:
    """Download NSE's ban list for the date that applies at *now*. Never raises.

    Reads the current file first. When that one names a day that no longer
    applies, the dated file of each acceptable date is tried, most wanted
    first, and is used only if the date INSIDE it is the date asked for.
    Runs on a worker thread with a hard timeout because NSE hosts can stall.
    The result is whatever was read, current or not: the caller judges.
    """
    now = _now(now)

    def _call() -> dict[str, Any]:
        from data.nse_indices import create_nse_session

        session, base_url = create_nse_session(
            timeout=_REQUEST_TIMEOUT_SEC, attempts=1)
        archive = _archive_base(base_url)
        found = _get(session, archive + _CURRENT_PATH)
        if found["ok"] and is_current(found["trade_date"], now):
            return found
        for day in reversed(acceptable_dates(now)):
            dated = _get(session, archive + _DATED_PATH.format(day=day))
            if dated["ok"] and dated["trade_date"] == day.isoformat():
                return dated
        return found

    pool = ThreadPoolExecutor(max_workers=1)
    try:
        return pool.submit(_call).result(timeout=timeout)
    except FuturesTimeout:
        logger.warning("NSE F&O ban list fetch timed out")
        return _unreadable(f"NSE did not respond within {timeout}s")
    except Exception as exc:  # noqa: BLE001 - a failed fetch must degrade, not crash
        logger.warning("NSE F&O ban list fetch failed: %s", exc)
        return _unreadable(str(exc))
    finally:
        # Do not wait for a stalled worker: the timeout above is the budget.
        pool.shutdown(wait=False)


def needs_fetch(entry: dict[str, Any] | None, now: dt.datetime | None = None,
                upgrade: bool = True) -> bool:
    """Whether the cached *entry* should be replaced from NSE at *now*.

    - No cache, or a cached list that no longer applies: yes.
    - A cached list for today's session after the close: it still applies,
      but the next trading day's is wanted. With *upgrade* ask again, at
      most once every ``_RECHECK_MINUTES``. The alert monitor passes
      ``upgrade=False``: it fetches only when the cache is not current.
    """
    now = _now(now)
    if entry is None or not is_current(entry["trade_date"], now):
        return True
    if not upgrade or _as_date(entry["trade_date"]) == wanted_date(now):
        return False
    try:
        checked = dt.datetime.fromisoformat(str(entry.get("checked_at")))
        age = now.replace(tzinfo=None) - checked.replace(tzinfo=None)
    except (TypeError, ValueError):
        return True
    return age >= dt.timedelta(minutes=_RECHECK_MINUTES) or age < dt.timedelta(0)


# ------------------------------------------------------------------ the view
def _view(entry: dict[str, Any] | None, now: dt.datetime,
          error: str = "") -> dict[str, Any]:
    """What the pages read: the list when it applies now, else "not checked".

    ``checked`` is True ONLY for a valid list whose own date applies at
    *now*. Everything else carries no symbols at all, so a stale list can
    never be used by mistake, and ``reason`` says why in plain words.
    """
    if entry is not None and is_current(entry["trade_date"], now):
        return {"checked": True, "reason": "",
                "trade_date": _as_date(entry["trade_date"]),
                "symbols": frozenset(clean_symbol(s) for s in entry["symbols"])}
    if entry is not None:
        day = _as_date(entry["trade_date"])
        reason = (f"the list on this machine is for {day.strftime('%d %b %Y')} "
                  f"and no longer applies")
        if error:
            reason += f"; NSE could not be read ({error})"
    else:
        reason = (f"NSE could not be read ({error})" if error
                  else "it has not been loaded yet")
    return {"checked": False, "reason": reason, "trade_date": None,
            "symbols": frozenset()}


def current_ban_list(now: dt.datetime | None = None) -> dict[str, Any]:
    """The ban list from the disk cache. NO network: safe on page load."""
    return _view(_read_cache(), _now(now))


def refresh_ban_list(now: dt.datetime | None = None,
                     upgrade: bool = True) -> dict[str, Any]:
    """Fetch the ban list if the cached one should be replaced. Never raises.

    The only function here that touches the network. A list that was read
    and parsed is cached whatever its date (its own date decides later
    whether it applies); a failed read leaves the cache as it was.
    """
    now = _now(now)
    try:
        entry = _read_cache()
        if not needs_fetch(entry, now, upgrade):
            return _view(entry, now)
        fetched = fetch_ban_list(now)
        if not fetched.get("ok"):
            return _view(entry, now, error=fetched.get("error") or "no data")
        # Never replace a list that applies now with one that does not.
        if (entry is not None and is_current(entry["trade_date"], now)
                and not is_current(fetched["trade_date"], now)):
            return _view(entry, now)
        fetched["checked_at"] = now.replace(tzinfo=None).isoformat(
            timespec="seconds")
        _write_cache(fetched)
        return _view(fetched, now)
    except Exception as exc:  # noqa: BLE001 - a warning must never stop a scan
        logger.warning("NSE F&O ban list refresh failed: %s", exc)
        return _view(None, now, error=str(exc))


# --------------------------------------------------------------- the answers
def ban_status(symbol: str, view: dict[str, Any] | None = None) -> str:
    """``IN_BAN``, ``NOT_IN_BAN`` or ``NOT_CHECKED`` for one symbol.

    *view* is what ``current_ban_list`` returned; read once per page and
    passed in, so a table of 200 rows reads the cache once.
    """
    if view is None:
        view = current_ban_list()
    if not view.get("checked"):
        return NOT_CHECKED
    return IN_BAN if clean_symbol(symbol) in view["symbols"] else NOT_IN_BAN


def _fno_watchlist() -> frozenset[str]:
    """Symbols of the saved "F&O Stocks" list (a local file, no network)."""
    try:
        from utils.helpers import load_predefined_watchlists

        fno = next((w for w in load_predefined_watchlists()
                    if "F&O" in w.get("name", "")), None)
        return frozenset(clean_symbol(s) for s in (fno or {}).get("symbols", []))
    except Exception:  # noqa: BLE001 - no list is an answer: nothing is F&O
        return frozenset()


def has_stock_options(symbol: str, lots_table: dict[str, Any] | None = None) -> bool:
    """Whether NSE lists stock options on *symbol*, from local files only.

    Today's cached market-lots table decides when there is one (it is NSE's
    own list); otherwise the saved "F&O Stocks" watchlist does. A stock
    with no listed options has no ban information to show.
    """
    table = lots_table if lots_table is not None else load_lot_sizes(cache_only=True)
    listed = has_listed_options(table, symbol)
    if listed is not None:
        return listed
    return clean_symbol(symbol) in _fno_watchlist()


def ban_info(symbol: str, view: dict[str, Any] | None = None,
             lots_table: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """The ban answer for one stock, ready to show, or None to show nothing.

    None is for a stock without listed options. Otherwise
    ``{"state", "trade_date", "date_text", "reason"}``; a stock named in a
    current list is in ban whatever the local F&O lists say.
    """
    if view is None:
        view = current_ban_list()
    state = ban_status(symbol, view)
    if state != IN_BAN and not has_stock_options(symbol, lots_table):
        return None
    day = view.get("trade_date")
    return {"state": state, "trade_date": day,
            "date_text": day.strftime("%d %b %Y") if day else "",
            "reason": view.get("reason", "")}


# ----------------------------------------------------------------- the words
def ban_title(info: dict[str, Any]) -> str:
    """Hover text of the BAN tag: "In F&O ban for 04 Jan 2027"."""
    return f"In F&O ban for {info['date_text']}"


def ban_warning(info: dict[str, Any]) -> str:
    """The Trade Plan tab's warning for a stock in ban."""
    return f"{ban_title(info)}: {BAN_RULE}"


def not_checked_caption(info_or_view: dict[str, Any]) -> str:
    """"F&O ban list not checked: <why>." for a caption."""
    reason = info_or_view.get("reason") or ""
    return f"{NOT_CHECKED_TEXT}: {reason}." if reason else f"{NOT_CHECKED_TEXT}."


def ban_summary(symbols: list[str], view: dict[str, Any] | None = None) -> str:
    """One line for above a results table, or "" when it has nothing to say.

    Counts the stocks of *symbols* that are in ban for the list's date, or
    says the list was not checked. Empty when none of the stocks has listed
    options: such a table has no ban information to show.
    """
    if view is None:
        view = current_ban_list()
    lots = load_lot_sizes(cache_only=True)
    infos = {s: ban_info(s, view, lots) for s in symbols}
    listed = [s for s, info in infos.items() if info is not None]
    if not listed:
        return ""
    if not view.get("checked"):
        return not_checked_caption(view)
    banned = sorted(s for s in listed if infos[s]["state"] == IN_BAN)
    day = view["trade_date"].strftime("%d %b %Y")
    if not banned:
        return f"F&O ban list for {day}: none of the stocks listed here is in ban."
    names = ", ".join(banned)
    if len(banned) == 1:
        return f"F&O ban list for {day}: 1 stock listed here is in ban ({names})."
    return (f"F&O ban list for {day}: {len(banned)} stocks listed here are "
            f"in ban ({names}).")
