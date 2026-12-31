"""Fetch current index constituents and F&O stock lists from NSE.

Index constituents (Nifty 50, Bank, IT, etc.) are fetched from
niftyindices.com CSV files — no session/cookie required, just a
browser-like User-Agent header.

F&O stocks come from NSE's official underlying list
(``/api/underlying-information``: ``data.UnderlyingList`` is stocks only,
``data.IndexList`` the index underlyings), with the OI-spurts feed kept as a
fallback — the OI feed only lists underlyings that have traded OI, so it ran
7 stocks short on 2026-12-30, the day new F&O entrants were added.

NSE's host is not hardcoded beyond the entry point: the homepage redirected
``www.nseindia.com`` → ``www.nseindia.in`` (verified 2026-12-30, HTTP 301),
so the session resolves the real host from the homepage's final URL and uses
it for the API calls and the Referer. Both hosts keep working either way.
"""

import csv
import json
import logging
import time
from io import StringIO
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests

logger = logging.getLogger(__name__)

_PREDEFINED_WL_PATH = Path(__file__).parent / "predefined_watchlists.json"

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:118.0) "
    "Gecko/20100101 Firefox/118.0"
)
_TIMEOUT = 30

# niftyindices.com CSV endpoints — no session needed, stable format.
# Each CSV has columns: Company Name, Industry, Symbol, Series, ISIN Code
_INDEX_CSV_URLS: dict[str, str] = {
    "Nifty 50": "https://www.niftyindices.com/IndexConstituent/ind_nifty50list.csv",
    "Nifty Next 50": "https://www.niftyindices.com/IndexConstituent/ind_niftynext50list.csv",
    "Nifty Auto": "https://www.niftyindices.com/IndexConstituent/ind_niftyautolist.csv",
    "Nifty Bank": "https://www.niftyindices.com/IndexConstituent/ind_niftybanklist.csv",
    "Nifty IT": "https://www.niftyindices.com/IndexConstituent/ind_niftyitlist.csv",
    "Nifty Pharma": "https://www.niftyindices.com/IndexConstituent/ind_niftypharmalist.csv",
    "Nifty Metal": "https://www.niftyindices.com/IndexConstituent/ind_niftymetallist.csv",
    "Nifty Energy": "https://www.niftyindices.com/IndexConstituent/ind_niftyenergylist.csv",
    "Nifty FMCG": "https://www.niftyindices.com/IndexConstituent/ind_niftyfmcglist.csv",
}

# The ONLY hardcoded NSE address: the entry point whose redirect names the
# real host (``www.nseindia.com`` 301s to ``www.nseindia.in`` as of
# 2026-12-30). Every API call and the Referer use the resolved host.
_NSE_HOME_URL = "https://www.nseindia.com/"

# F&O underlying lists, as paths joined to the resolved host.
# Official list: data.UnderlyingList = stocks only, data.IndexList = indices.
_FNO_OFFICIAL_PATH = "/api/underlying-information"
# Fallback: lists only underlyings with traded OI, so brand-new F&O entrants
# can be missing on their first day (7 short on 2026-12-30).
_FNO_FALLBACK_PATH = "/api/live-analysis-oi-spurts-underlyings"

# Guard: a fetched F&O list this much smaller than the saved one is treated
# as a failed fetch, never applied — a truncated NSE response must not wipe
# the universe.
_MIN_FNO_PLAUSIBLE_RATIO = 0.8


def _base_from_url(url: str) -> str:
    """``scheme://host`` of a URL — the API base the homepage resolved to."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _create_nse_session(
    timeout: int = _TIMEOUT, attempts: int = 3,
) -> tuple[requests.Session, str]:
    """Authenticated NSE session plus the API base URL it resolved.

    NSE requires a session cookie from the homepage before API calls work,
    and the homepage may redirect to a different host (``.com`` → ``.in``).
    The final URL after redirects names the host the cookies belong to, so
    that host serves the API calls and the Referer.

    The defaults (30s, up to 2 retries) serve the watchlist refresh, which
    is an explicit user action. Interactive callers on the dashboard's load
    path pass a short ``timeout`` and ``attempts=1`` — a page must degrade,
    not stall.
    """
    session = requests.Session()
    session.headers.update({
        "User-Agent": _UA,
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.5",
        "Accept-Encoding": "gzip, deflate",
        "Referer": _NSE_HOME_URL,
    })
    base_url = _base_from_url(_NSE_HOME_URL)
    for attempt in range(attempts):
        try:
            resp = session.get(_NSE_HOME_URL, timeout=timeout)
            base_url = _base_from_url(resp.url)
            session.headers["Referer"] = base_url + "/"
            return session, base_url
        except requests.exceptions.Timeout:
            if attempt < attempts - 1:
                time.sleep(1)
                continue
            raise
    return session, base_url


def _fetch_index_csv(name: str) -> list[str]:
    """Fetch index constituents from niftyindices.com CSV."""
    url = _INDEX_CSV_URLS[name]
    resp = requests.get(url, headers={"User-Agent": _UA}, timeout=_TIMEOUT)
    resp.raise_for_status()
    reader = csv.DictReader(StringIO(resp.text))
    symbols: list[str] = []
    for row in reader:
        symbol = row.get("Symbol", "").strip()
        if symbol:
            symbols.append(symbol)
    return sorted(symbols)


# Index underlyings that appear in F&O data but are not individual
# stocks — these must be excluded from the F&O stock watchlist.
_INDEX_UNDERLYINGS = {
    "NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "NIFTYFPI",
}


def _is_index_label(symbol: str) -> bool:
    """True for index-underlying labels the F&O feed mixes among stocks.

    The OI-spurts payload carries no instrument-type field, so the label
    itself is the only signal. NSE brands every index derivative
    NIFTY-something (BANKNIFTY, NIFTYFPI, NIFTYNXT50...), and no NSE equity
    ticker contains "NIFTY" (checked against the 2,374-stock master), so the
    substring rule also catches future index launches — NIFTYFPI drifted
    into the watchlist precisely because the fixed set above predates it.
    """
    return symbol in _INDEX_UNDERLYINGS or "NIFTY" in symbol.upper()


def _clean_symbols(raw: list[str]) -> list[str]:
    """De-duplicated, sorted stock symbols with index labels filtered out."""
    return sorted({
        s for s in (str(x).strip() for x in raw)
        if s and " " not in s and not _is_index_label(s)
    })


def _fetch_fno_official(session: requests.Session, base_url: str) -> list[str]:
    """F&O stocks from NSE's official underlying list.

    ``data.UnderlyingList`` is stocks only (indices live in
    ``data.IndexList``), but ``_is_index_label`` still runs as a defensive
    filter — NIFTYFPI drifted into the watchlist once before.
    """
    resp = session.get(base_url + _FNO_OFFICIAL_PATH, timeout=_TIMEOUT)
    resp.raise_for_status()
    payload = resp.json().get("data") or {}
    rows = payload.get("UnderlyingList") or []
    return _clean_symbols(
        row["symbol"] for row in rows
        if isinstance(row, dict) and row.get("symbol")
    )


def _fetch_fno_fallback(session: requests.Session, base_url: str) -> list[str]:
    """F&O stocks from the OI-spurts feed — fallback only.

    This feed lists only underlyings with traded OI, so stocks that joined
    F&O the same day can be absent.
    """
    resp = session.get(base_url + _FNO_FALLBACK_PATH, timeout=_TIMEOUT)
    resp.raise_for_status()
    data = resp.json().get("data", [])
    return _clean_symbols(
        item["symbol"] for item in data
        if isinstance(item, dict) and "symbol" in item
    )


def _fetch_fno_stocks(
    session: requests.Session, base_url: str,
) -> tuple[list[str], str]:
    """``(symbols, source)`` — official list first, OI spurts as fallback."""
    try:
        symbols = _fetch_fno_official(session, base_url)
        if symbols:
            return symbols, "official"
        logger.warning("Official F&O list came back empty — using OI spurts")
    except Exception as exc:  # noqa: BLE001 — any failure falls back
        logger.warning("Official F&O list failed (%s) — using OI spurts", exc)
    return _fetch_fno_fallback(session, base_url), "fallback"


def _write_watchlists(updated_list: list[dict[str, Any]]) -> None:
    """Write the watchlists file atomically (temp file, then replace).

    A crash mid-write must never leave a half-written JSON behind — every
    page load parses this file.
    """
    tmp = _PREDEFINED_WL_PATH.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(updated_list, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    tmp.replace(_PREDEFINED_WL_PATH)


def _invalidate_watchlist_cache() -> None:
    """Clear the loader's lru_cache so every caller sees the new file.

    Imported lazily: utils.helpers is import-light, but keeping the import
    out of module scope removes any chance of a cycle if helpers ever grows
    a data/ import.
    """
    from utils.helpers import load_predefined_watchlists

    load_predefined_watchlists.cache_clear()


def refresh_all_watchlists() -> dict[str, Any]:
    """Fetch all index constituents and F&O stocks, update the JSON file.

    Returns a summary dict with per-list change details:
      - updated: list names that had changes (added/removed stocks)
      - unchanged: list names fetched successfully but with no diff
      - failed: list names with error descriptions
      - changes: {name: {"added": [...], "removed": [...]}} per updated list
      - total_symbols: {name: count} for all successfully fetched lists
      - fno_source: "official" | "fallback" — which NSE feed supplied F&O

    The file is rewritten (atomically) only when at least one list actually
    changed, and the loader cache is cleared so the UI sees the new counts
    without an app restart.
    """
    results: dict[str, Any] = {
        "updated": [],
        "unchanged": [],
        "failed": [],
        "changes": {},
        "total_symbols": {},
        "fno_source": None,
        "fno_removals_skipped": [],
    }

    # Load current watchlists to preserve order and descriptions
    try:
        current = json.loads(_PREDEFINED_WL_PATH.read_text(encoding="utf-8"))
    except Exception:
        current = []
    wl_by_name = {w["name"]: w for w in current}

    # Fetch index CSVs (no session needed, can batch quickly)
    for name, url in _INDEX_CSV_URLS.items():
        try:
            symbols = _fetch_index_csv(name)
            if symbols:
                # Compare old vs new to identify added/removed stocks
                old_symbols = set(wl_by_name[name]["symbols"]) if name in wl_by_name else set()
                new_symbols = set(symbols)
                added = sorted(new_symbols - old_symbols)
                removed = sorted(old_symbols - new_symbols)

                if name in wl_by_name:
                    wl_by_name[name]["symbols"] = symbols
                else:
                    wl_by_name[name] = {
                        "name": name,
                        "description": f"{name} index constituents",
                        "symbols": symbols,
                    }

                # Classify as updated (has diff) or unchanged (same stocks)
                if added or removed:
                    results["updated"].append(name)
                    results["changes"][name] = {"added": added, "removed": removed}
                else:
                    results["unchanged"].append(name)
                results["total_symbols"][name] = len(symbols)
            else:
                results["failed"].append(f"{name}: empty response")
        except Exception as e:
            logger.warning("Failed to fetch %s: %s", name, e)
            results["failed"].append(f"{name}: {e}")
        time.sleep(0.3)

    # Fetch F&O stocks (needs session cookie from NSE homepage)
    try:
        session, base_url = _create_nse_session()
        time.sleep(0.5)
        fno_symbols, fno_source = _fetch_fno_stocks(session, base_url)
        results["fno_source"] = fno_source
        old_fno = set(wl_by_name["F&O Stocks"]["symbols"]) if "F&O Stocks" in wl_by_name else set()
        if not fno_symbols:
            results["failed"].append("F&O Stocks: empty response")
        elif old_fno and len(fno_symbols) < _MIN_FNO_PLAUSIBLE_RATIO * len(old_fno):
            # A truncated response must never wipe the universe.
            results["failed"].append(
                f"F&O Stocks: fetched only {len(fno_symbols)} symbols vs "
                f"{len(old_fno)} saved — implausible, keeping the saved list"
            )
        else:
            if fno_source == "fallback" and old_fno:
                # The OI-spurts feed lists only underlyings with traded OI, so
                # a stock genuinely in F&O can be absent from it (7 were on
                # 2026-12-30, their first day). A fallback refresh therefore
                # only ADDS: saved symbols missing from the feed are kept and
                # reported, never removed. Removals need the official list.
                results["fno_removals_skipped"] = sorted(
                    old_fno - set(fno_symbols))
                fno_symbols = sorted(old_fno | set(fno_symbols))
            new_fno = set(fno_symbols)
            added = sorted(new_fno - old_fno)
            removed = sorted(old_fno - new_fno)

            if "F&O Stocks" in wl_by_name:
                wl_by_name["F&O Stocks"]["symbols"] = fno_symbols
            else:
                wl_by_name["F&O Stocks"] = {
                    "name": "F&O Stocks",
                    "description": "All stocks eligible for Futures & Options trading",
                    "symbols": fno_symbols,
                }

            if added or removed:
                results["updated"].append("F&O Stocks")
                results["changes"]["F&O Stocks"] = {"added": added, "removed": removed}
            else:
                results["unchanged"].append("F&O Stocks")
            results["total_symbols"]["F&O Stocks"] = len(fno_symbols)
    except Exception as e:
        logger.warning("Failed to fetch F&O stocks: %s", e)
        results["failed"].append(f"F&O Stocks: {e}")

    # Rewrite the file ONLY when something changed, atomically, and clear the
    # loader cache so every open page sees the new lists without a restart.
    if results["updated"]:
        ordered_names = [w["name"] for w in current]
        for name in wl_by_name:
            if name not in ordered_names:
                ordered_names.append(name)
        _write_watchlists([wl_by_name[n] for n in ordered_names if n in wl_by_name])
        _invalidate_watchlist_cache()

    return results
