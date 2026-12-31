"""NSE watchlist refresh: sources, guards, host resolution, cache clearing.

Index-underlying labels never reach the stock list (the substring rule exists
because NIFTYFPI drifted into the F&O watchlist the day FPI 150 derivatives
launched). The F&O list now comes from NSE's OFFICIAL underlying list with
the OI-spurts feed as a fallback — the OI feed lists only underlyings with
traded OI, so it ran 7 stocks short on 2026-12-30, the day new F&O entrants
were added. No test here touches the network or the real watchlists file,
and none hard-codes today's stock counts.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from data import nse_indices  # noqa: E402
from data.nse_indices import (  # noqa: E402
    _base_from_url,
    _fetch_fno_fallback,
    _fetch_fno_official,
    _fetch_fno_stocks,
    _is_index_label,
)

_BASE = "https://www.nseindia.in"


# ---------------------------------------------------------------------------
# Index-label filter
# ---------------------------------------------------------------------------

def test_known_and_future_index_labels_are_recognised():
    for label in ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY",
                  "NIFTYNXT50", "NIFTYFPI", "NIFTYSOMETHINGNEW"]:
        assert _is_index_label(label), label


def test_equity_symbols_are_not_index_labels():
    for symbol in ["RELIANCE", "ATHERENERG", "MAHABANK", "SAGILITY",
                   "M&M", "BAJAJ-AUTO", "CUPID", "GROWW", "LENSKART"]:
        assert not _is_index_label(symbol), symbol


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------

class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class _FakeSession:
    """Serves a distinct payload per URL path; records what was requested."""

    def __init__(self, by_path: dict):
        self._by_path = by_path
        self.requested: list[str] = []

    def get(self, url, timeout=None):
        self.requested.append(url)
        for path, payload in self._by_path.items():
            if url.endswith(path):
                if isinstance(payload, Exception):
                    raise payload
                return _FakeResponse(payload)
        raise AssertionError(f"unexpected URL fetched: {url}")


_OFFICIAL_SHAPE = {"data": {
    "IndexList": ["NIFTY", "BANKNIFTY", "FINNIFTY"],
    "UnderlyingList": [
        {"symbol": "RELIANCE", "underlying": "RIL", "serialNumber": 1},
        {"symbol": "CUPID", "underlying": "Cupid", "serialNumber": 2},
        {"symbol": "GROWW", "underlying": "Groww", "serialNumber": 3},
        {"symbol": "RELIANCE", "underlying": "duplicate row", "serialNumber": 4},
        {"symbol": "NIFTYFPI", "underlying": "index label leak", "serialNumber": 5},
        {"underlying": "row without symbol"},
    ],
}}

_OI_SHAPE = {"data": [
    {"symbol": "NIFTY"},
    {"symbol": "NIFTYFPI"},
    {"symbol": "NIFTY 50"},            # space-separated variant
    {"symbol": "RELIANCE"},
    {"symbol": "ATHERENERG"},
    {"symbol": "ATHERENERG"},          # duplicate
    {"latestOI": 1},                   # row without a symbol key
]}


# ---------------------------------------------------------------------------
# F&O sources: official primary, OI-spurts fallback
# ---------------------------------------------------------------------------

def test_official_source_parses_dedupes_and_filters_index_labels():
    session = _FakeSession({"/api/underlying-information": _OFFICIAL_SHAPE})
    assert _fetch_fno_official(session, _BASE) == ["CUPID", "GROWW", "RELIANCE"]


def test_fallback_source_drops_index_rows_keeps_equities():
    session = _FakeSession(
        {"/api/live-analysis-oi-spurts-underlyings": _OI_SHAPE})
    assert _fetch_fno_fallback(session, _BASE) == ["ATHERENERG", "RELIANCE"]


def test_fetch_prefers_official_and_reports_source():
    session = _FakeSession({
        "/api/underlying-information": _OFFICIAL_SHAPE,
        "/api/live-analysis-oi-spurts-underlyings": _OI_SHAPE,
    })
    symbols, source = _fetch_fno_stocks(session, _BASE)
    assert source == "official"
    assert symbols == ["CUPID", "GROWW", "RELIANCE"]
    assert not any("oi-spurts" in url for url in session.requested)


def test_fetch_falls_back_when_official_raises():
    session = _FakeSession({
        "/api/underlying-information": RuntimeError("edge block"),
        "/api/live-analysis-oi-spurts-underlyings": _OI_SHAPE,
    })
    symbols, source = _fetch_fno_stocks(session, _BASE)
    assert source == "fallback"
    assert symbols == ["ATHERENERG", "RELIANCE"]


def test_fetch_falls_back_when_official_is_empty():
    session = _FakeSession({
        "/api/underlying-information": {"data": {"UnderlyingList": []}},
        "/api/live-analysis-oi-spurts-underlyings": _OI_SHAPE,
    })
    symbols, source = _fetch_fno_stocks(session, _BASE)
    assert source == "fallback"
    assert symbols == ["ATHERENERG", "RELIANCE"]


# ---------------------------------------------------------------------------
# Host resolution
# ---------------------------------------------------------------------------

def test_base_from_url_extracts_scheme_and_host():
    assert _base_from_url("https://www.nseindia.in/") == "https://www.nseindia.in"
    assert _base_from_url("https://www.nseindia.com/market") == "https://www.nseindia.com"


def test_session_follows_homepage_redirect_to_new_host(monkeypatch):
    class _RedirectedResponse:
        url = "https://www.nseindia.in/"

    class _RedirectingSession:
        def __init__(self):
            self.headers = {}

        def get(self, url, timeout=None):
            return _RedirectedResponse()

    monkeypatch.setattr(nse_indices.requests, "Session", _RedirectingSession)
    session, base_url = nse_indices._create_nse_session()
    assert base_url == "https://www.nseindia.in"
    assert session.headers["Referer"] == "https://www.nseindia.in/"


# ---------------------------------------------------------------------------
# refresh_all_watchlists: guard, conditional write, cache clearing
# ---------------------------------------------------------------------------

_SAVED = [{
    "name": "F&O Stocks",
    "description": "All stocks eligible for Futures & Options trading",
    "symbols": [f"STOCK{i:03d}" for i in range(100)],
}]


@pytest.fixture
def refresh_harness(tmp_path, monkeypatch):
    """Offline refresh: no index CSVs, fake NSE session, tmp watchlists file."""
    wl_path = tmp_path / "predefined_watchlists.json"
    wl_path.write_text(json.dumps(_SAVED, indent=2) + "\n", encoding="utf-8")
    monkeypatch.setattr(nse_indices, "_PREDEFINED_WL_PATH", wl_path)
    monkeypatch.setattr(nse_indices, "_INDEX_CSV_URLS", {})
    monkeypatch.setattr(nse_indices, "_create_nse_session",
                        lambda: (object(), _BASE))
    monkeypatch.setattr(nse_indices.time, "sleep", lambda _s: None)

    # Point the loader at the same tmp file and leave its cache clean for
    # the rest of the suite.
    from utils import helpers
    monkeypatch.setattr(helpers, "_PREDEFINED_WL_PATH", wl_path)
    helpers.load_predefined_watchlists.cache_clear()
    yield wl_path
    helpers.load_predefined_watchlists.cache_clear()


def _set_fno(monkeypatch, symbols, source="official"):
    monkeypatch.setattr(nse_indices, "_fetch_fno_stocks",
                        lambda session, base: (list(symbols), source))


def test_implausibly_small_list_keeps_saved_file(refresh_harness, monkeypatch):
    wl_path = refresh_harness
    before = wl_path.read_text(encoding="utf-8")
    _set_fno(monkeypatch, ["STOCK001", "STOCK002"])   # 2 vs 100 saved

    result = nse_indices.refresh_all_watchlists()

    assert any("implausible" in msg for msg in result["failed"])
    assert result["updated"] == []
    assert wl_path.read_text(encoding="utf-8") == before


def test_unchanged_lists_do_not_rewrite_the_file(refresh_harness, monkeypatch):
    wl_path = refresh_harness
    writes = []
    monkeypatch.setattr(nse_indices, "_write_watchlists",
                        lambda lists: writes.append(lists))
    _set_fno(monkeypatch, _SAVED[0]["symbols"])

    result = nse_indices.refresh_all_watchlists()

    assert result["unchanged"] == ["F&O Stocks"]
    assert result["updated"] == []
    assert writes == []
    assert wl_path.read_text(encoding="utf-8").endswith("\n")


def test_changed_list_writes_atomically_and_clears_loader_cache(
        refresh_harness, monkeypatch):
    from utils.helpers import load_predefined_watchlists

    wl_path = refresh_harness
    # Prime the loader cache with the OLD contents.
    assert len(load_predefined_watchlists()[0]["symbols"]) == 100

    new_symbols = _SAVED[0]["symbols"] + ["NEWSTOCK"]
    _set_fno(monkeypatch, new_symbols)

    result = nse_indices.refresh_all_watchlists()

    assert result["updated"] == ["F&O Stocks"]
    assert result["changes"]["F&O Stocks"]["added"] == ["NEWSTOCK"]
    assert result["fno_source"] == "official"
    # File rewritten (atomically — no temp file left behind) ...
    on_disk = json.loads(wl_path.read_text(encoding="utf-8"))
    assert "NEWSTOCK" in on_disk[0]["symbols"]
    assert not wl_path.with_suffix(".json.tmp").exists()
    # ... and the loader cache was cleared, so callers see the new list.
    assert "NEWSTOCK" in load_predefined_watchlists()[0]["symbols"]


def test_fallback_refresh_is_additive_only(refresh_harness, monkeypatch):
    """Fallback adds new symbols but never removes saved ones.

    The OI-spurts feed lists only traded-OI underlyings, so a saved stock
    absent from it is NOT evidence it left F&O.
    """
    from utils.helpers import load_predefined_watchlists

    wl_path = refresh_harness
    # Feed knows one new symbol but is missing two saved ones.
    feed = [s for s in _SAVED[0]["symbols"] if s not in ("STOCK001", "STOCK002")]
    _set_fno(monkeypatch, feed + ["NEWSTOCK"], source="fallback")

    result = nse_indices.refresh_all_watchlists()

    assert result["fno_source"] == "fallback"
    assert result["updated"] == ["F&O Stocks"]
    assert result["changes"]["F&O Stocks"]["added"] == ["NEWSTOCK"]
    assert result["changes"]["F&O Stocks"]["removed"] == []
    assert result["fno_removals_skipped"] == ["STOCK001", "STOCK002"]
    on_disk = json.loads(wl_path.read_text(encoding="utf-8"))[0]["symbols"]
    assert "NEWSTOCK" in on_disk
    assert "STOCK001" in on_disk and "STOCK002" in on_disk
    load_predefined_watchlists.cache_clear()


def test_fallback_subset_counts_as_unchanged(refresh_harness, monkeypatch):
    wl_path = refresh_harness
    before = wl_path.read_text(encoding="utf-8")
    cache_clears = []
    monkeypatch.setattr(nse_indices, "_invalidate_watchlist_cache",
                        lambda: cache_clears.append(True))
    writes = []
    monkeypatch.setattr(nse_indices, "_write_watchlists",
                        lambda lists: writes.append(lists))
    # Feed is a strict subset of the saved list: nothing to add.
    _set_fno(monkeypatch, _SAVED[0]["symbols"][:90], source="fallback")

    result = nse_indices.refresh_all_watchlists()

    assert result["unchanged"] == ["F&O Stocks"]
    assert result["updated"] == []
    assert result["fno_removals_skipped"] == sorted(_SAVED[0]["symbols"][90:])
    assert writes == [] and cache_clears == []
    assert wl_path.read_text(encoding="utf-8") == before


def test_fallback_with_no_saved_list_is_used_as_is(refresh_harness, monkeypatch):
    wl_path = refresh_harness
    wl_path.write_text("[]\n", encoding="utf-8")   # first run: no saved F&O
    # The real fetchers return sorted symbols (_clean_symbols); mirror that.
    _set_fno(monkeypatch, ["AAA", "BBB"], source="fallback")

    result = nse_indices.refresh_all_watchlists()

    assert result["updated"] == ["F&O Stocks"]
    assert result["fno_removals_skipped"] == []
    on_disk = json.loads(wl_path.read_text(encoding="utf-8"))
    assert on_disk[0]["symbols"] == ["AAA", "BBB"]


def test_official_source_still_removes_departed_symbols(refresh_harness, monkeypatch):
    wl_path = refresh_harness
    smaller = _SAVED[0]["symbols"][:90]            # 90 of 100: above the guard
    _set_fno(monkeypatch, smaller, source="official")

    result = nse_indices.refresh_all_watchlists()

    assert result["updated"] == ["F&O Stocks"]
    assert result["changes"]["F&O Stocks"]["removed"] == sorted(_SAVED[0]["symbols"][90:])
    assert result["fno_removals_skipped"] == []
    assert len(json.loads(wl_path.read_text(encoding="utf-8"))[0]["symbols"]) == 90


def test_empty_fno_response_is_a_failure_not_a_wipe(refresh_harness, monkeypatch):
    wl_path = refresh_harness
    before = wl_path.read_text(encoding="utf-8")
    _set_fno(monkeypatch, [])

    result = nse_indices.refresh_all_watchlists()

    assert any("empty" in msg for msg in result["failed"])
    assert wl_path.read_text(encoding="utf-8") == before
