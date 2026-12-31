"""Live option-chain fetch through the app's own NSE session.

fetch_option_chain must keep its contract whatever NSE does: explicit fetch,
20s worker budget, per-expiry merge up to _MAX_EXPIRIES, a failed expiry
drops only that expiry, never raises, {"ok": False, ...} on failure. The
session and endpoints are mocked — no live network in tests.
"""
from __future__ import annotations

import time

import pytest

from data import nse_options


# ---------------------------------------------------------------------------
# Fakes: a session whose /api/option-chain-contract-info and
# /api/option-chain-v3 responses are supplied per test.
# ---------------------------------------------------------------------------

class _FakeResponse:
    def __init__(self, payload, raise_http=False, raise_json=False):
        self._payload = payload
        self._raise_http = raise_http
        self._raise_json = raise_json

    def raise_for_status(self):
        if self._raise_http:
            raise RuntimeError("HTTP 403")

    def json(self):
        if self._raise_json:
            raise ValueError("Expecting value: line 1 column 1")
        return self._payload


class _FakeSession:
    """Routes contract-info to one response and v3 to a per-expiry response.

    A v3 entry may be an Exception instance, raised on request.
    """

    def __init__(self, contract_info, v3_by_expiry):
        self.contract_info = contract_info
        self.v3_by_expiry = v3_by_expiry

    def get(self, url, params=None, timeout=None):
        if url.endswith("/api/option-chain-contract-info"):
            if isinstance(self.contract_info, Exception):
                raise self.contract_info
            return self.contract_info
        if url.endswith("/api/option-chain-v3"):
            out = self.v3_by_expiry[(params or {}).get("expiry")]
            if isinstance(out, Exception):
                raise out
            return out
        raise AssertionError(f"unexpected URL {url}")


def _v3_payload(expiries_listed, expiry_in_records, strikes, spot=1220.7):
    """A one-expiry option-chain-v3 payload in NSE's live shape.

    ``strikes`` is [(strike, iv), ...]; records-level expiry dates are
    '25-Jan-2027' style while strike records carry '25-01-2027' style,
    matching the live endpoint (verified 2026-12-31).
    """
    rows = []
    for strike, iv in strikes:
        rec = {
            "expiryDate": expiry_in_records,
            "strikePrice": strike,
            "lastPrice": 5.0,
            "impliedVolatility": iv,
            "openInterest": 10,
            "totalTradedVolume": 3,
            "buyPrice1": 4.9,
            "sellPrice1": 5.1,
        }
        rows.append({"CE": dict(rec), "PE": dict(rec)})
    return {"records": {
        "data": rows,
        "expiryDates": list(expiries_listed),
        "underlyingValue": spot,
        "timestamp": "30-Dec-2026 15:45:00",
    }}


_EXPIRIES = ["25-Jan-2027", "23-Feb-2027"]


def _patch_session(monkeypatch, session):
    from data import nse_indices

    monkeypatch.setattr(
        nse_indices, "create_nse_session",
        lambda timeout=30, attempts=3: (session, "https://www.nseindia.in"))


# ---------------------------------------------------------------------------
# fetch_option_chain
# ---------------------------------------------------------------------------

def test_chain_merges_all_listed_expiries(monkeypatch):
    session = _FakeSession(
        _FakeResponse({"expiryDates": _EXPIRIES}),
        {
            "25-Jan-2027": _FakeResponse(_v3_payload(
                _EXPIRIES, "25-01-2027", [(1200, 22.5), (1240, 0)])),
            "23-Feb-2027": _FakeResponse(_v3_payload(
                _EXPIRIES, "23-02-2027", [(1200, 24.0)])),
        })
    _patch_session(monkeypatch, session)

    chain = nse_options.fetch_option_chain("RELIANCE.NS")

    assert chain["ok"] is True
    assert chain["spot"] == 1220.7
    assert chain["covered_expiries"] == ["2027-01-25", "2027-02-23"]
    assert len(chain["strikes"]) == 6          # (2 + 1) strikes x CE/PE
    jan_ce = chain["strikes"][("2027-01-25", 1200.0, "CE")]
    assert jan_ce["iv"] == 22.5 and jan_ce["bid"] == 4.9 and jan_ce["ask"] == 5.1
    # IV of 0 is NSE's "no quote" -> missing, never 0.0
    assert chain["strikes"][("2027-01-25", 1240.0, "CE")]["iv"] is None
    assert chain["fetch_errors"] == []


def test_chain_keeps_other_expiries_when_one_fails(monkeypatch):
    session = _FakeSession(
        _FakeResponse({"expiryDates": _EXPIRIES}),
        {
            "25-Jan-2027": _FakeResponse(_v3_payload(
                _EXPIRIES, "25-01-2027", [(1200, 22.5)])),
            "23-Feb-2027": RuntimeError("edge reset"),
        })
    _patch_session(monkeypatch, session)

    chain = nse_options.fetch_option_chain("RELIANCE")

    assert chain["ok"] is True
    assert chain["covered_expiries"] == ["2027-01-25"]
    assert len(chain["fetch_errors"]) == 1
    assert "23-Feb-2027" in chain["fetch_errors"][0]


def test_chain_with_no_expiries_is_empty_chain_failure(monkeypatch):
    session = _FakeSession(_FakeResponse({"expiryDates": []}), {})
    _patch_session(monkeypatch, session)

    chain = nse_options.fetch_option_chain("RELIANCE")

    assert chain["ok"] is False
    assert chain["error"] == "empty chain returned"
    assert chain["strikes"] == {}


def test_chain_times_out_within_budget(monkeypatch):
    class _SlowSession:
        def get(self, url, params=None, timeout=None):
            time.sleep(0.5)
            return _FakeResponse({"expiryDates": []})

    _patch_session(monkeypatch, _SlowSession())

    chain = nse_options.fetch_option_chain("RELIANCE", timeout=0.1)

    assert chain["ok"] is False
    assert "did not respond" in chain["error"]


def test_chain_non_json_response_fails_cleanly(monkeypatch):
    session = _FakeSession(_FakeResponse({}, raise_json=True), {})
    _patch_session(monkeypatch, session)

    chain = nse_options.fetch_option_chain("RELIANCE")

    assert chain["ok"] is False
    assert chain["error"]
    assert chain["strikes"] == {}


def test_chain_http_error_fails_cleanly(monkeypatch):
    session = _FakeSession(_FakeResponse({}, raise_http=True), {})
    _patch_session(monkeypatch, session)

    chain = nse_options.fetch_option_chain("RELIANCE")

    assert chain["ok"] is False
    assert "403" in chain["error"]


# ---------------------------------------------------------------------------
# Jugaad source live quote: retired path fails fast, no network attempt
# ---------------------------------------------------------------------------

def test_jugaad_fetch_quote_fails_fast_without_network(monkeypatch):
    from data.sources.jugaad import JugaadDataSource

    # Any attempt to build NSELive would be a network call — forbid it.
    import jugaad_data.nse as jn

    def _boom(*_a, **_k):
        raise AssertionError("fetch_quote must not touch NSELive")

    monkeypatch.setattr(jn, "NSELive", _boom)

    quote = JugaadDataSource().fetch_quote("RELIANCE.NS")

    assert quote["symbol"] == "RELIANCE"
    assert quote["current_price"] == 0.0
    assert "no working NSE per-equity quote endpoint" in quote["error"]
