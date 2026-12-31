"""Option-enabled index snapshot configuration and ordering."""

from __future__ import annotations

from data import market_indices


def test_index_set_contains_current_nse_and_bse_option_underlyings():
    # FINNIFTY/MIDCPNIFTY are Yahoo's long-form symbols: ^CNXFIN quotes a
    # different/stale series (~28,506 vs FINNIFTY's real ~26,280).
    assert market_indices.INDEX_TICKERS == {
        "NIFTY 50": "^NSEI",
        "BANK NIFTY": "^NSEBANK",
        "FINNIFTY": "NIFTY_FIN_SERVICE.NS",
        "MIDCPNIFTY": "NIFTY_MID_SELECT.NS",
        "NIFTY NEXT 50": "^NSMIDCP",
        "NIFTY INDIA FPI 150": "",
        "BSE SENSEX": "^BSESN",
        "BSE BANKEX": "BSE-BANK.BO",
    }


def test_fetch_all_indices_preserves_display_order(monkeypatch):
    def fake_snapshot(name: str, ticker: str):
        return {
            "name": name,
            "ticker": ticker,
            "last": 1.0,
            "change": 0.0,
            "change_pct": 0.0,
            "spark": [],
            "ema20": 1.0,
            "above_ema20": False,
            "ok": True,
        }

    monkeypatch.setattr(market_indices, "fetch_index_snapshot", fake_snapshot)
    monkeypatch.setattr(market_indices, "fetch_nse_index_quotes", lambda: {})
    snapshots = market_indices.fetch_all_indices()

    assert [row["name"] for row in snapshots] == list(market_indices.INDEX_TICKERS)


class _FakeNseResponse:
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


class _FakeNseSession:
    def __init__(self, response=None, raise_on_get=None):
        self._response = response
        self._raise = raise_on_get

    def get(self, url, timeout=None):
        if self._raise is not None:
            raise self._raise
        return self._response


def _patch_nse_session(monkeypatch, **kwargs):
    from data import nse_indices

    session = _FakeNseSession(**kwargs)
    monkeypatch.setattr(
        nse_indices, "_create_nse_session",
        lambda timeout=30, attempts=3: (session, "https://www.nseindia.in"))


def test_nse_index_quotes_keyed_by_wanted_names(monkeypatch):
    payload = {"data": [
        {"index": "NIFTY 50", "last": 25078.65, "variation": -196.2,
         "percentChange": -0.78},
        {"index": "NIFTY INDIA FPI 150", "last": 1577.05, "variation": -10.55,
         "percentChange": -0.66},
        {"index": "NIFTY SOME OTHER INDEX", "last": 1.0, "variation": 0.0,
         "percentChange": 0.0},
    ]}
    _patch_nse_session(monkeypatch, response=_FakeNseResponse(payload))

    quotes = market_indices.fetch_nse_index_quotes()

    assert quotes["NIFTY 50"]["last"] == 25078.65
    assert quotes["NIFTY INDIA FPI 150"]["percentChange"] == -0.66
    assert "NIFTY SOME OTHER INDEX" not in quotes


def test_nse_index_quotes_return_empty_on_http_error(monkeypatch):
    _patch_nse_session(monkeypatch,
                       response=_FakeNseResponse({}, raise_http=True))
    assert market_indices.fetch_nse_index_quotes() == {}


def test_nse_index_quotes_return_empty_on_timeout(monkeypatch):
    _patch_nse_session(monkeypatch, raise_on_get=TimeoutError("timed out"))
    assert market_indices.fetch_nse_index_quotes() == {}


def test_nse_index_quotes_return_empty_on_non_json(monkeypatch):
    _patch_nse_session(monkeypatch,
                       response=_FakeNseResponse({}, raise_json=True))
    assert market_indices.fetch_nse_index_quotes() == {}


def test_nse_quote_supplies_current_value_when_history_is_unavailable(monkeypatch):
    monkeypatch.setattr(
        market_indices,
        "fetch_index_snapshot",
        lambda name, ticker: market_indices._empty(name, ticker),
    )
    monkeypatch.setattr(
        market_indices,
        "fetch_nse_index_quotes",
        lambda: {
            "NIFTY MIDCAP SELECT": {
                "last": 15000.0,
                "variation": 75.0,
                "percentChange": 0.5,
            }
        },
    )

    rows = {row["name"]: row for row in market_indices.fetch_all_indices()}
    assert rows["MIDCPNIFTY"]["ok"] is True
    assert rows["MIDCPNIFTY"]["last"] == 15000.0
    assert rows["MIDCPNIFTY"]["change_pct"] == 0.5
    assert rows["MIDCPNIFTY"]["ema20"] is None


def test_single_history_bar_uses_live_quote_and_does_not_claim_ema(monkeypatch):
    import pandas as pd

    frame = pd.DataFrame({
        "Open": [102.0],
        "High": [106.0],
        "Low": [101.0],
        "Close": [105.0],
    })

    class FakeTicker:
        fast_info = {"lastPrice": 105.0, "previousClose": 100.0}

        def history(self, **_kwargs):
            return frame

    monkeypatch.setattr(market_indices.yf, "Ticker", lambda _ticker: FakeTicker())

    snapshot = market_indices.fetch_index_snapshot("BSE BANKEX", "BSE-BANK.BO")

    assert snapshot["last"] == 105.0
    assert snapshot["change"] == 5.0
    assert snapshot["change_pct"] == 5.0
    assert snapshot["ema20"] is None
    assert snapshot["above_ema20"] is None
