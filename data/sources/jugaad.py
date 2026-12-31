"""Jugaad Data source — fetches OHLCV history directly from NSE via jugaad-data.

Uses the jugaad-data library which scrapes NSE's official website.
No credentials required. Historical data is reliable; live quotes
may fail when the market is closed (NSE returns empty responses).
"""

import os
from datetime import date, timedelta

import pandas as pd

from data.sources.base import (
    DataSource,
    drop_incomplete_bars,
    fill_missing_sessions,
)
from utils.logger import get_logger

logger = get_logger(__name__)

# jugaad-data's stock_df takes no timeout and NSE's per-symbol historical
# endpoint can stall: a BAJAJHLDNG request was observed hanging for twelve
# minutes before failing to parse. Analysis iterates over a whole watchlist,
# so one stalled symbol would block every stock behind it. The call is run on
# a worker thread and abandoned past this budget — the request itself cannot
# be cancelled, but the wait is bounded.
_FETCH_TIMEOUT_SEC = 30

# Period string to days mapping for converting yfinance-style
# period strings to date ranges that jugaad-data expects.
_PERIOD_DAYS: dict[str, int] = {
    "1mo": 30,
    "3mo": 90,
    "6mo": 180,
    "1y": 365,
    "2y": 730,
    "5y": 1825,
    "10y": 3650,
    "max": 7300,
}


class JugaadDataSource(DataSource):
    """Fetches equity data from NSE via the jugaad-data library."""

    def __init__(self) -> None:
        self._connected = False

    def connect(self, credentials: dict[str, str] | None = None) -> None:
        """Verify jugaad-data is importable and prime its cache directory."""
        try:
            # Ensure cache directories exist to avoid FileExistsError
            # from jugaad-data's caching mechanism on first use.
            cache_dir = os.path.expanduser("~/.cache/nsehistory-stock")
            os.makedirs(cache_dir, exist_ok=True)
            from jugaad_data.nse import stock_df  # noqa: F401
            self._connected = True
            logger.info("Jugaad Data source initialised")
        except ImportError:
            logger.error("jugaad-data not installed: pip install jugaad-data")
            self._connected = False
        except Exception as exc:
            logger.warning("Jugaad Data init error: %s", exc)
            self._connected = False

    def is_connected(self) -> bool:
        return self._connected

    def validate_credentials(self, credentials: dict[str, str]) -> bool:
        """Always valid — no credentials needed."""
        return True

    def fetch_quote(self, symbol: str) -> dict:
        """Live per-equity quotes are unavailable — fail fast, no network.

        As of 2026-12-31 no working NSE per-equity quote endpoint was found
        on www.nseindia.in (none found; getSymbolData not ruled out):
        /api/quote-equity (what jugaad's NSELive stock_quote calls) is
        edge-blocked with a 403, and the alternatives tried
        (/api/equity-stockIndices, /api/chart-databyindex) are gone or empty.
        NSELive itself is also broken by its hardcoded Host header
        (REFINEMENT_PLAN issue #12). Attempting the call would spend a
        session warm-up plus a request only to fail, so this returns the
        standard failure shape immediately. Historical data (fetch_history)
        is unaffected.
        """
        clean_symbol = symbol.replace(".NS", "").upper()
        reason = ("no working NSE per-equity quote endpoint found "
                  "(quote-equity is edge-blocked, checked 2026-12-31; "
                  "getSymbolData not ruled out)")
        logger.warning("Jugaad live quote unavailable for %s: %s",
                       clean_symbol, reason)
        return {
            "symbol": clean_symbol,
            "current_price": 0.0,
            "open": 0.0,
            "high": 0.0,
            "low": 0.0,
            "volume": 0,
            "change": 0.0,
            "change_pct": 0.0,
            "error": f"Quote unavailable: {reason}",
        }

    def fetch_history(
        self,
        symbol: str,
        period: str = "1y",
        interval: str = "1d",
    ) -> pd.DataFrame:
        """Fetch OHLCV history from NSE via jugaad-data.

        Converts the period string to a date range and renames columns
        to match the standard Open/High/Low/Close/Volume format.
        Only daily interval is supported; weekly/monthly are resampled.
        """
        clean_symbol = symbol.replace(".NS", "").upper()
        days = _PERIOD_DAYS.get(period, 365)
        end_date = date.today()
        start_date = end_date - timedelta(days=days)

        try:
            from concurrent.futures import ThreadPoolExecutor, TimeoutError as _Timeout

            from jugaad_data.nse import stock_df

            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(
                    stock_df,
                    symbol=clean_symbol,
                    from_date=start_date,
                    to_date=end_date,
                    series="EQ",
                )
                try:
                    raw = future.result(timeout=_FETCH_TIMEOUT_SEC)
                except _Timeout:
                    logger.warning(
                        "NSE did not respond for %s within %ds — giving up on this symbol",
                        clean_symbol, _FETCH_TIMEOUT_SEC,
                    )
                    return pd.DataFrame(
                        columns=["Open", "High", "Low", "Close", "Volume"]
                    )
            if raw is None or raw.empty:
                logger.warning("No data returned for %s", clean_symbol)
                return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"])

            # Rename jugaad-data columns to standard OHLCV format
            df = raw.rename(columns={
                "OPEN": "Open",
                "HIGH": "High",
                "LOW": "Low",
                "CLOSE": "Close",
                "VOLUME": "Volume",
                "DATE": "Date",
            })

            # NSE reports timestamps in UTC (18:30 UTC = midnight IST next day),
            # so .date() returns the previous calendar day. Convert to IST
            # and normalize to midnight so dates align with actual trading days.
            df["Date"] = (
                pd.to_datetime(df["Date"])
                .dt.tz_localize("UTC")
                .dt.tz_convert("Asia/Kolkata")
                .dt.normalize()
            )
            df = df.sort_values("Date")
            df = df.set_index("Date")
            df = df[["Open", "High", "Low", "Close", "Volume"]]

            # Resample for weekly/monthly intervals if requested
            if interval == "1wk":
                df = df.resample("W").agg({
                    "Open": "first", "High": "max",
                    "Low": "min", "Close": "last", "Volume": "sum",
                }).dropna()
            elif interval == "1mo":
                df = df.resample("ME").agg({
                    "Open": "first", "High": "max",
                    "Low": "min", "Close": "last", "Volume": "sum",
                }).dropna()

            df = drop_incomplete_bars(df)

            # stock_raw splits the range with break_dates and fetches the
            # chunks in parallel, concatenating whatever comes back — a
            # 5-year daily request is 61 calls to NSE and the chunk holding
            # the newest session is routinely lost to rate limiting. The
            # bhavcopy fill rebuilds whichever recent sessions went missing.
            if interval == "1d":
                df = fill_missing_sessions(df, clean_symbol)

            logger.info("Fetched %d bars for %s via Jugaad Data", len(df), clean_symbol)
            return df
        except Exception as exc:
            logger.error("Jugaad history fetch failed for %s: %s", clean_symbol, exc)
            return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"])
