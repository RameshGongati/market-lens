"""Position size for a bought stock option (M31, options only).

Nothing here touches the network or the real ``~/.market-lens``: NSE's lot
file and option chain are hand-made, and the preferences file and the lot
cache are redirected to ``tmp_path`` for every test.

The standing example: trading money 5,00,000 at 2% risk.
    limit = 5,00,000 x 2 / 100 = 10,000
"""

from __future__ import annotations

import datetime as dt
import logging
import math
import sys
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config.preferences as prefs_mod  # noqa: E402
import data.nse_lot_sizes as lots_mod  # noqa: E402
import ui.components.option_sizing as sizing_ui  # noqa: E402
import ui.pages.settings as settings_page  # noqa: E402
import utils.export as export_mod  # noqa: E402
from alerts.telegram import format_zone_alert  # noqa: E402
from analysis import position_size as ps  # noqa: E402
from analysis.trade_plan import attach_trade_plan  # noqa: E402
from pdf_reader import pdf_text  # noqa: E402
from utils.helpers import format_inr  # noqa: E402

TODAY = dt.date(2027, 1, 20)
JAN = dt.date(2027, 1, 25)      # 5 days away
FEB = dt.date(2027, 2, 23)      # 34 days away
MAR = dt.date(2027, 3, 30)

# NSE's market-lots file, cut down. Cells are padded exactly as NSE pads them.
# INFY is mid-revision: 400 a lot for January, 500 from February.
# GODFRYPHLP has a January contract only, so February is a blank cell.
LOTS_CSV = (
    "UNDERLYING                          ,SYMBOL    ,JAN-27     ,FEB-27     ,MAR-27     ,JUN-27     \n"
    "NIFTY 50                            ,NIFTY     ,65         ,65         ,65         ,65         \n"
    "Derivatives on Individual Securities,Symbol    ,JAN-27     ,FEB-27     ,MAR-27     ,           \n"
    "INFOSYS LIMITED                     ,INFY      ,400        ,500        ,500        ,           \n"
    "MAHINDRA & MAHINDRA LTD             ,M&M       ,200        ,200        ,200        ,           \n"
    "GODFREY PHILLIPS INDIA LT           ,GODFRYPHLP,275        ,           ,           ,           \n"
)


@pytest.fixture(autouse=True)
def _private_files(tmp_path, monkeypatch):
    """Preferences and the lot cache live in tmp_path for every test."""
    monkeypatch.setattr(prefs_mod, "_APP_DIR", tmp_path)
    monkeypatch.setattr(prefs_mod, "_PREFS_FILE", tmp_path / "user_preferences.json")
    monkeypatch.setattr(lots_mod, "_DISK_CACHE", tmp_path / "lot_sizes")
    monkeypatch.setattr(export_mod, "get_export_dir", lambda: tmp_path)


def _plan(category: str = "demand") -> dict:
    """A plan around 1,300 with ATR 20, so the buffer is 0.1 x 20 = 2.

    demand 1300-1280: entry 1300 + 2 = 1302, stop loss 1280 - 2 = 1278
    supply 1300-1320: entry 1300 - 2 = 1298, stop loss 1320 + 2 = 1322
    """
    if category == "demand":
        zone = {"category": "demand", "zone_type": "DBR", "proximal": 1300.0,
                "distal": 1280.0, "odd_score": 7.0, "is_fresh": True,
                "is_tradeable": True, "zone_strength": "Strong",
                "entry_recommendation": "Entry Type 1 (aggressive)"}
        result = {"current_price": 1310.0, "demand_zones": [zone],
                  "supply_zones": [], "atr14": 20.0, "trend": "UP"}
    else:
        zone = {"category": "supply", "zone_type": "RBD", "proximal": 1300.0,
                "distal": 1320.0, "odd_score": 7.0, "is_fresh": True,
                "is_tradeable": True, "zone_strength": "Strong",
                "entry_recommendation": "Entry Type 1 (aggressive)"}
        result = {"current_price": 1290.0, "demand_zones": [],
                  "supply_zones": [zone], "atr14": 20.0, "trend": "DOWN"}
    return attach_trade_plan(result, "Daily", "1y")["trade_plan"]


def _size(**over) -> dict:
    """size_position on the standing example; override any input by name."""
    inputs = dict(symbol="INFY", money=500000, risk_pct=2.0, plan=_plan(),
                  option_type="CE", strike=1300.0, expiry=FEB,
                  record={"ask": 20.0, "ltp": 19.5, "iv": 25.0},
                  lot_size=500, today=TODAY)
    return ps.size_position(**{**inputs, **over})


# ----------------------------------------------------------------- the limit
def test_limit_is_money_times_risk():
    assert ps.risk_limit(500000, 2) == 10000.0          # 5,00,000 x 2%
    assert ps.risk_limit(500000, 0.25) == 1250.0        # the smallest risk
    assert ps.risk_limit(123456, 1.5) == 1851.84        # 123456 x 0.015
    for unset in (None, "", 0, -5, "abc", float("nan")):
        assert ps.risk_limit(unset, 2) is None


def test_risk_stays_inside_its_range():
    assert ps.clean_risk_pct(2) == 2.0
    assert ps.clean_risk_pct(0.1) == 0.25               # below the minimum
    assert ps.clean_risk_pct(0.25) == 0.25
    assert ps.clean_risk_pct(10) == 10.0
    assert ps.clean_risk_pct(25) == 10.0                # above the maximum
    assert ps.clean_risk_pct(None) == 2.0               # unreadable -> default
    assert ps.clean_risk_pct("x") == 2.0


# ---------------------------------------------------------------------- lots
def test_exact_fit_is_one_lot():
    # 20.00 x 500 = 10,000 = the limit exactly  ->  floor(10000 / 10000) = 1
    size = _size()
    assert size["ok"] and size["lots"] == 1
    assert size["cost_per_lot"] == 10000.0 and size["limit"] == 10000.0
    assert size["total_cost"] == 10000.0
    assert size["headline"] == "1 lot"
    assert size["contract"] == "INFY 23 Feb 2027 1300 CE"


def test_one_rupee_over_the_limit_is_zero_lots():
    # 100.01 x 100 = 10,001: one rupee more than the 10,000 limit.
    over = _size(record={"ask": 100.01}, lot_size=100)
    assert over["cost_per_lot"] == 10001.0 and over["lots"] == 0
    # 100.00 x 100 = 10,000: fits.
    assert _size(record={"ask": 100.00}, lot_size=100)["lots"] == 1


def test_lots_round_down():
    # 19.00 x 100 = 1,900 a lot.  floor(10000 / 1900) = 5  (5 lots = 9,500;
    # a sixth would make 11,400).
    size = _size(record={"ask": 19.0}, lot_size=100)
    assert size["lots"] == 5 and size["total_cost"] == 9500.0
    assert size["headline"] == "5 lots"


def test_zero_lots_is_an_answer_not_an_error():
    # 60.00 x 500 = 30,000 a lot against a 10,000 limit.
    size = _size(record={"ask": 60.0})
    assert size["ok"] is True and size["reason"] == ""
    assert size["lots"] == 0 and size["total_cost"] == 0.0
    assert size["headline"] == "0 lots: too big for your limit"
    assert (size["cost_per_lot"], size["limit"]) == (30000.0, 10000.0)


@pytest.mark.parametrize("unset", [None, "", 0])
def test_money_not_set_gives_no_size(unset):
    size = _size(money=unset)
    assert size["ok"] is False and size["lots"] is None
    assert size["limit"] is None and size["total_cost"] is None
    assert "Trading money is not set" in size["reason"]
    # What does not depend on the money is still worked out for the page.
    assert size["cost_per_lot"] == 10000.0


def test_no_premium_gives_no_size():
    for record in ({"ask": 0, "ltp": 0}, {"ask": None, "ltp": None}, {}, None):
        size = _size(record=record)
        assert size["ok"] is False and size["lots"] is None
        assert size["premium"] is None and size["cost_per_lot"] is None
        assert size["reason"] == "This contract has no ask and no last traded price."


def test_unknown_lot_size_gives_no_size():
    size = _size(lot_size=None)
    assert size["ok"] is False and size["lots"] is None
    assert size["cost_per_lot"] is None            # never premium x a guess
    assert "no lot size" in size["reason"]


def test_no_trade_plan_gives_no_size():
    for plan in (None, {"ok": False, "reason": "No zone agrees with the trend"}):
        size = _size(plan=plan)
        assert size["ok"] is False and size["lots"] is None
        assert size["reason"] == "No trade plan, so there is nothing to size."
        assert size["estimate"]["available"] is False


# ------------------------------------------------------------------- premium
def test_ask_is_used_before_the_last_traded_price():
    both = ps.pick_premium({"ask": 20.0, "ltp": 18.0})
    assert (both["price"], both["source"]) == (20.0, "Ask price")

    # No ask: the last traded price stands in and says so.
    last = ps.pick_premium({"ask": 0, "ltp": 18.0})
    assert last["price"] == 18.0
    assert last["source"] == "Last traded price (no ask quoted)"

    # 20.00 x 500 = 10,000 -> 1 lot on the ask.  18.00 x 500 = 9,000 -> still
    # 1 lot, but sized on 18 only because there is no ask.
    assert _size(record={"ask": 20.0, "ltp": 9.0})["cost_per_lot"] == 10000.0
    no_ask = _size(record={"ask": None, "ltp": 9.0})
    assert no_ask["cost_per_lot"] == 4500.0 and no_ask["lots"] == 2
    assert no_ask["premium_source"] == "Last traded price (no ask quoted)"


# ----------------------------------------------------------------- lot sizes
def test_lot_file_is_parsed_by_symbol_and_month():
    table = lots_mod.parse_market_lots(LOTS_CSV)
    assert table["lots"]["INFY"] == {"JAN-27": 400, "FEB-27": 500, "MAR-27": 500}
    assert table["lots"]["M&M"]["JAN-27"] == 200
    assert table["lots"]["NIFTY"]["JUN-27"] == 65      # the index block's far month
    assert table["kinds"] == {"NIFTY": "index", "INFY": "stock", "M&M": "stock",
                              "GODFRYPHLP": "stock"}
    # A blank cell is "no contract that month", not a zero and not a copy.
    assert table["lots"]["GODFRYPHLP"] == {"JAN-27": 275}


def test_lot_size_follows_the_chosen_expiry():
    table = {"ok": True, **lots_mod.parse_market_lots(LOTS_CSV)}
    assert lots_mod.month_label(JAN) == "JAN-27"
    assert lots_mod.lot_size_for(table, "INFY", JAN) == 400
    assert lots_mod.lot_size_for(table, "INFY", FEB) == 500
    assert lots_mod.lot_size_for(table, "infy.ns", FEB) == 500

    # The same premium sizes differently in the two months.
    #   January : 10.00 x 400 = 4,000 a lot -> floor(10000 / 4000) = 2 lots
    #   February: 10.00 x 500 = 5,000 a lot -> floor(10000 / 5000) = 2 lots
    #   at 12.50: 5,000 (2 lots) in January, 6,250 (1 lot) in February
    record = {"ask": 12.5}
    jan = _size(expiry=JAN, record=record,
                lot_size=lots_mod.lot_size_for(table, "INFY", JAN))
    feb = _size(expiry=FEB, record=record,
                lot_size=lots_mod.lot_size_for(table, "INFY", FEB))
    assert (jan["lot_size"], jan["cost_per_lot"], jan["lots"]) == (400, 5000.0, 2)
    assert (feb["lot_size"], feb["cost_per_lot"], feb["lots"]) == (500, 6250.0, 1)


def test_a_missing_lot_size_is_never_filled_in():
    table = {"ok": True, **lots_mod.parse_market_lots(LOTS_CSV)}
    assert lots_mod.lot_size_for(table, "GODFRYPHLP", JAN) == 275
    assert lots_mod.lot_size_for(table, "GODFRYPHLP", FEB) is None   # blank month
    assert lots_mod.lot_size_for(table, "ZOMATO", JAN) is None       # not listed
    assert lots_mod.lot_size_for(table, "INFY", dt.date(2027, 4, 27)) is None
    assert lots_mod.lot_size_for({"ok": False}, "INFY", JAN) is None
    assert lots_mod.lot_size_for(None, "INFY", JAN) is None

    assert lots_mod.has_listed_options(table, "INFY") is True
    assert lots_mod.has_listed_options(table, "ZOMATO") is False
    assert lots_mod.has_listed_options(table, "NIFTY") is False      # an index
    assert lots_mod.has_listed_options({"ok": False}, "INFY") is None  # unknown


class _FakeResponse:
    def __init__(self, text: str):
        self.text = text
        self.headers = {"Last-Modified": "Tue, 29 Dec 2026 18:12:04 GMT"}

    def raise_for_status(self) -> None:
        return None


def _fake_nse(monkeypatch, text: str) -> list[str]:
    """Stand in for the app's NSE session; returns the list of URLs asked for."""
    import data.nse_indices as nse

    asked: list[str] = []

    class _Session:
        def get(self, url, timeout=None):
            asked.append(url)
            return _FakeResponse(text)

    monkeypatch.setattr(
        nse, "create_nse_session",
        lambda timeout=30, attempts=3: (_Session(), "https://www.nseindia.in"))
    return asked


def _full_csv() -> str:
    """LOTS_CSV padded to a plausible size: the guard rejects tiny files."""
    extra = "".join(
        f"STOCK {i:<29},STK{i:<7},100        ,100        ,100        ,           \n"
        for i in range(120))
    return LOTS_CSV + extra


def test_lot_file_comes_from_nse_archives_on_the_resolved_host(monkeypatch):
    asked = _fake_nse(monkeypatch, _full_csv())
    table = lots_mod.fetch_market_lots()
    assert asked == ["https://nsearchives.nseindia.in/content/fo/fo_mktlots.csv"]
    assert table["ok"] and table["source"] == asked[0]
    assert table["lots"]["INFY"]["FEB-27"] == 500
    assert table["last_modified"] == "Tue, 29 Dec 2026 18:12:04 GMT"


def test_an_error_page_is_not_taken_for_the_lot_file(monkeypatch):
    # Four symbols parse out of LOTS_CSV: far fewer than the real ~230.
    _fake_nse(monkeypatch, LOTS_CSV)
    assert lots_mod.fetch_market_lots()["ok"] is False
    _fake_nse(monkeypatch, "<html><title>NSE - Page Not Found</title></html>")
    failed = lots_mod.fetch_market_lots()
    assert failed["ok"] is False and failed["lots"] == {}


def test_lot_sizes_are_cached_for_one_calendar_day(monkeypatch):
    asked = _fake_nse(monkeypatch, _full_csv())
    monday = dt.date(2027, 1, 18)

    # Nothing cached yet: cache_only must not fetch.
    assert lots_mod.load_lot_sizes(cache_only=True, today=monday)["ok"] is False
    assert asked == []

    monkeypatch.setattr(lots_mod, "get_current_ist_time",
                        lambda: dt.datetime(2027, 1, 18, 10, 0))
    first = lots_mod.load_lot_sizes(today=monday)
    assert first["ok"] and len(asked) == 1
    assert (lots_mod._DISK_CACHE / "fo_mktlots.json").is_file()

    # Same day: served from disk, with or without cache_only.
    assert lots_mod.load_lot_sizes(today=monday)["lots"]["INFY"]["JAN-27"] == 400
    assert lots_mod.load_lot_sizes(cache_only=True, today=monday)["ok"] is True
    assert len(asked) == 1

    # Next day: the cache is stale. cache_only says so; a load fetches again.
    tuesday = dt.date(2027, 1, 19)
    assert lots_mod.load_lot_sizes(cache_only=True, today=tuesday)["ok"] is False
    monkeypatch.setattr(lots_mod, "get_current_ist_time",
                        lambda: dt.datetime(2027, 1, 19, 10, 0))
    assert lots_mod.load_lot_sizes(today=tuesday)["ok"] and len(asked) == 2


def test_a_failed_lot_fetch_is_not_cached(monkeypatch):
    _fake_nse(monkeypatch, "not the file")
    assert lots_mod.load_lot_sizes(today=TODAY)["ok"] is False
    assert not (lots_mod._DISK_CACHE / "fo_mktlots.json").exists()


# ---------------------------------------------------------- contract defaults
def test_default_expiry_is_the_nearest_at_least_ten_days_away():
    # From 20 Jan: 25 Jan is 5 days away, 23 Feb is 34.
    assert ps.default_expiry([MAR, JAN, FEB], TODAY) == FEB
    # Exactly 10 days qualifies; 9 does not.
    assert ps.default_expiry([JAN, FEB], dt.date(2027, 1, 15)) == JAN     # 10 days
    assert ps.default_expiry([JAN, FEB], dt.date(2027, 1, 16)) == FEB     # 9 days
    # Nothing far enough: the furthest listed. Expired dates never count.
    assert ps.default_expiry([JAN], TODAY) == JAN
    assert ps.default_expiry([dt.date(2027, 1, 19)], TODAY) is None
    assert ps.default_expiry([], TODAY) is None


def test_default_strike_is_nearest_the_stock_price():
    strikes = [1340.0, 1260.0, 1300.0, 1320.0, 1280.0]
    assert ps.default_strike(strikes, 1312.0) == 1320.0   # 8 away beats 12
    assert ps.default_strike(strikes, 1291.0) == 1300.0
    assert ps.default_strike(strikes, 1310.0) == 1300.0   # a tie: the lower
    assert ps.default_strike(strikes, 5000.0) == 1340.0
    assert ps.default_strike([], 1310.0) is None
    assert ps.default_strike(strikes, None) is None


def test_a_demand_plan_buys_a_call_and_a_supply_plan_a_put():
    assert ps.option_type_for(_plan("demand")) == "CE"
    assert ps.option_type_for(_plan("supply")) == "PE"


def _chain() -> dict:
    """A loaded chain: three expiries, five strikes, both sides.

    February 1300 CE asks 40.00 (the default contract); January 1300 CE
    asks 25.00. The 1340 strike is listed for February only.
    """
    strikes = {}
    for expiry in (JAN, FEB, MAR):
        for strike in (1260.0, 1280.0, 1300.0, 1320.0, 1340.0):
            if strike == 1340.0 and expiry != FEB:
                continue
            for side in ("CE", "PE"):
                strikes[(expiry.isoformat(), strike, side)] = {
                    "ask": 30.0, "ltp": 29.0, "iv": 25.0, "bid": 28.0,
                    "oi": 1000, "volume": 100}
    strikes[(FEB.isoformat(), 1300.0, "CE")].update(ask=40.0, ltp=39.5)
    strikes[(JAN.isoformat(), 1300.0, "CE")].update(ask=25.0, ltp=24.0)
    strikes[(FEB.isoformat(), 1320.0, "CE")].update(ask=0, ltp=31.0, iv=None)
    return {"ok": True, "error": "", "spot": 1310.0,
            "chain_timestamp": "20-Jan-2027 14:30:00",
            "expiries": [JAN, FEB, MAR],
            "covered_expiries": [e.isoformat() for e in (JAN, FEB, MAR)],
            "fetch_errors": [], "strikes": strikes}


def test_contract_choices_and_the_resolved_contract():
    choices = ps.contract_choices(_chain(), "CE", TODAY)
    assert list(choices) == [JAN, FEB, MAR]
    assert choices[JAN] == [1260.0, 1280.0, 1300.0, 1320.0]
    assert choices[FEB][-1] == 1340.0

    # Defaults: nearest expiry 10+ days away, strike nearest 1310 (tie -> lower).
    assert ps.resolve_contract(choices, 1310.0, TODAY) == (FEB, 1300.0)
    # The user's picks are kept while the chain carries them.
    assert ps.resolve_contract(choices, 1310.0, TODAY, JAN, 1280.0) == (JAN, 1280.0)
    # 1340 is not listed for January: back to the default strike.
    assert ps.resolve_contract(choices, 1310.0, TODAY, JAN, 1340.0) == (JAN, 1300.0)
    # An expiry the chain no longer has: back to the default expiry.
    gone = dt.date(2026, 12, 29)
    assert ps.resolve_contract(choices, 1310.0, TODAY, gone, 1300.0) == (FEB, 1300.0)

    # After 25 Jan that expiry is no longer offered.
    assert JAN not in ps.contract_choices(_chain(), "CE", dt.date(2027, 1, 26))
    assert ps.contract_choices({"ok": False}, "CE", TODAY) == {}
    assert ps.resolve_contract({}, 1310.0, TODAY) == (None, None)


# ------------------------------------------------------------- Black-Scholes
def test_black_scholes_matches_the_textbook_case():
    # S = K = 100, one year, r = 5%, volatility 20%:
    #   d1 = (0 + (0.05 + 0.02) x 1) / 0.2 = 0.35      d2 = 0.15
    #   call = 100 N(0.35) - 100 e^-0.05 N(0.15) = 10.4506
    #   put  = call - 100 + 100 e^-0.05           =  5.5735   (put-call parity)
    call = ps.black_scholes_price("CE", 100.0, 100.0, 365, 20.0, rate=0.05)
    put = ps.black_scholes_price("PE", 100.0, 100.0, 365, 20.0, rate=0.05)
    assert call == pytest.approx(10.4506, abs=1e-4)
    assert put == pytest.approx(5.5735, abs=1e-4)
    assert call - put == pytest.approx(100.0 - 100.0 * math.exp(-0.05), abs=1e-9)

    # On expiry day an option is worth its intrinsic value.
    assert ps.black_scholes_price("CE", 1310.0, 1300.0, 0, 25.0) == 10.0
    assert ps.black_scholes_price("PE", 1310.0, 1300.0, 0, 25.0) == 0.0
    # No volatility, no price.
    assert ps.black_scholes_price("CE", 1310.0, 1300.0, 30, 0) is None
    assert ps.black_scholes_price("CE", 1310.0, 1300.0, 30, None) is None


def test_estimated_loss_moves_the_right_way_for_a_call():
    # Demand plan: entry 1302, stop loss 1278. The stock FALLS to its stop
    # loss, so the call is worth less there.
    est = ps.estimated_loss_at_stop("CE", 1300.0, 25.0, 34, 1302.0, 1278.0)
    assert est["available"]
    assert est["value_at_entry"] > est["value_at_stop"] > 0
    assert est["loss_per_share"] == pytest.approx(
        est["value_at_entry"] - est["value_at_stop"])
    # A 24-point fall in the stock cannot cost a call more than 24 points.
    assert 0 < est["loss_per_share"] < 24.0
    assert "IV of 25.0%" in est["assumptions"] and "34 days" in est["assumptions"]
    assert "6.5%" in est["assumptions"]            # INTEREST_RATE, stated


def test_estimated_loss_moves_the_right_way_for_a_put():
    # Supply plan: entry 1298, stop loss 1322. The stock RISES to its stop
    # loss, so the put is worth less there.
    est = ps.estimated_loss_at_stop("PE", 1300.0, 25.0, 34, 1298.0, 1322.0)
    assert est["available"]
    assert est["value_at_entry"] > est["value_at_stop"] > 0
    assert 0 < est["loss_per_share"] < 24.0

    # The same move priced as the WRONG option would be a gain, not a loss:
    # the estimate floors at zero rather than report a negative loss.
    wrong = ps.estimated_loss_at_stop("CE", 1300.0, 25.0, 34, 1298.0, 1322.0)
    assert wrong["loss_per_share"] == 0.0


def test_estimated_loss_is_not_available_without_iv():
    for iv in (None, 0, 0.0):
        est = ps.estimated_loss_at_stop("CE", 1300.0, iv, 34, 1302.0, 1278.0)
        assert est["available"] is False
        assert est["reason"].startswith("Not available")
    size = _size(record={"ask": 20.0, "iv": None})
    assert size["ok"] and size["estimate"]["available"] is False


def test_the_estimate_never_changes_the_size():
    with_iv = _size(record={"ask": 20.0, "iv": 25.0})
    without = _size(record={"ask": 20.0, "iv": None})
    assert with_iv["lots"] == without["lots"] == 1
    assert with_iv["total_cost"] == without["total_cost"] == 10000.0
    # Per lot = per share x 500; with one lot the total is the same figure.
    est = with_iv["estimate"]
    assert est["loss_per_lot"] == pytest.approx(est["loss_per_share"] * 500)
    assert est["loss_total"] == pytest.approx(est["loss_per_lot"] * 1)
    # The estimate is less than the whole premium, which is what is sized on.
    assert est["loss_per_lot"] < with_iv["cost_per_lot"]


def test_notes_and_the_physical_settlement_caution():
    far = _size(expiry=FEB)                         # 34 days away
    assert far["days_to_expiry"] == 34
    assert any("charges are not included" in n for n in far["notes"])
    assert any("Check it again when the stock reaches the entry" in n
               for n in far["notes"])
    assert not any("physically settled" in n for n in far["notes"])

    near = _size(expiry=JAN)                        # 5 days away
    assert any("physically settled" in n for n in near["notes"])
    # 7 days is inside the window, 8 is not.
    seven = _size(expiry=JAN, today=dt.date(2027, 1, 18))
    eight = _size(expiry=JAN, today=dt.date(2027, 1, 17))
    assert any("physically settled" in n for n in seven["notes"])
    assert not any("physically settled" in n for n in eight["notes"])


# ------------------------------------------------------------------ settings
def test_preferences_default_to_no_money_and_two_percent():
    prefs = prefs_mod.load_preferences()
    assert prefs["trading_money"] is None
    assert prefs["risk_per_trade_pct"] == 2.0

    prefs_mod.save_preferences({"trading_money": 500000.0, "risk_per_trade_pct": 1.5})
    saved = prefs_mod.load_preferences()
    assert (saved["trading_money"], saved["risk_per_trade_pct"]) == (500000.0, 1.5)
    assert prefs_mod._PREFS_FILE.parent.name != ".market-lens"   # tmp_path


def test_settings_show_the_rupee_limit():
    assert settings_page.position_limit_text(500000, 2) == (
        "Most one trade may lose: \u20b910,000 (2% of \u20b95,00,000).")
    # 1,23,456 x 1.5% = 1,851.84
    assert settings_page.position_limit_text(123456, 1.5) == (
        "Most one trade may lose: \u20b91,851.84 (1.5% of \u20b91,23,456).")
    assert settings_page.position_limit_text(None, 2).startswith(
        "Trading money is not set")


def test_settings_callback_saves_both_values(monkeypatch):
    import types

    stub = types.SimpleNamespace(session_state={
        "set_trading_money": 500000.0, "set_risk_per_trade": 1.0})
    monkeypatch.setattr(settings_page, "st", stub)
    settings_page._save_position_sizing()
    saved = prefs_mod.load_preferences()
    assert (saved["trading_money"], saved["risk_per_trade_pct"]) == (500000.0, 1.0)
    # The confirmation does not repeat the amounts.
    assert stub.session_state["settings_flash"] == (
        "success", "Position sizing settings saved.")

    # Emptying the box saves "not set", never zero.
    stub.session_state["set_trading_money"] = None
    settings_page._save_position_sizing()
    assert prefs_mod.load_preferences()["trading_money"] is None


def test_rupees_use_indian_grouping():
    assert format_inr(500000) == "\u20b95,00,000"
    assert format_inr(10000) == "\u20b910,000"
    assert format_inr(999) == "\u20b9999"
    assert format_inr(12345678) == "\u20b91,23,45,678"
    assert format_inr(1851.84, 2) == "\u20b91,851.84"
    assert format_inr(None) == "\u2014"


# ------------------------------------------------------------------- privacy
# An amount chosen so that neither it nor its limit can appear by accident:
#   4,87,651 x 2% = 9,753.02
_SECRET_MONEY = 487651
_SECRET_MARKS = ("487651", "4,87,651", "487,651", "9753", "9,753")


def test_trading_money_never_reaches_logs_exports_or_telegram(caplog):
    caplog.set_level(logging.DEBUG)
    prefs_mod.save_preferences({"trading_money": float(_SECRET_MONEY),
                                "risk_per_trade_pct": 2.0})
    prefs = prefs_mod.load_preferences()

    zone = {"category": "demand", "zone_type": "DBR", "proximal": 1300.0,
            "distal": 1280.0, "odd_score": 7.0, "is_fresh": True,
            "is_tradeable": True, "zone_strength": "Strong",
            "entry_recommendation": "Entry Type 1 (aggressive)"}
    result = attach_trade_plan(
        {"symbol": "INFY", "current_price": 1310.0, "demand_zones": [zone],
         "supply_zones": [], "all_zones": [zone], "atr14": 20.0, "trend": "UP",
         "status": "bullish", "strength": "Strong", "change_pct": 0.5,
         "summary": "Trend: UP"}, "Daily", "1y")
    before = dict(result)

    size = ps.size_position(
        symbol="INFY", money=prefs["trading_money"],
        risk_pct=prefs["risk_per_trade_pct"], plan=result["trade_plan"],
        option_type="CE", strike=1300.0, expiry=FEB,
        record={"ask": 20.0, "iv": 25.0}, lot_size=500, today=TODAY)
    assert size["ok"] and size["limit"] == 9753.02      # the secret WAS used
    # Sizing leaves the analysis result alone: it is what gets exported,
    # saved as the last scan and turned into alerts.
    assert result == before

    import openpyxl

    workbook = openpyxl.load_workbook(
        export_mod.export_to_excel({"INFY": result}, "WL", "Demand/Supply Zones"))
    excel = " ".join(str(cell) for sheet in workbook for row in
                     sheet.iter_rows(values_only=True) for cell in row)
    pdf = pdf_text(export_mod.export_to_pdf({"INFY": result}, "WL",
                                            "Demand/Supply Zones"))
    telegram = format_zone_alert("INFY", 1310.0, zone, 0.7, "UP",
                                 plan=result["trade_plan"])
    for name, text in (("log", caplog.text), ("excel", excel), ("pdf", pdf),
                       ("telegram", telegram)):
        assert text, name
        for mark in _SECRET_MARKS:
            assert mark not in text, f"{mark} found in {name}"


def test_nothing_that_leaves_the_machine_reads_the_sizing_settings():
    # Exports, Telegram, the monitor and the database have no business with
    # the trading money, so none of them may even name it.
    outward = [ROOT / "utils" / "export.py", ROOT / "alert_monitor.py",
               ROOT / "storage" / "database.py", ROOT / "utils" / "logger.py",
               *sorted((ROOT / "alerts").glob("*.py"))]
    assert len(outward) > 6
    for path in outward:
        source = path.read_text(encoding="utf-8")
        for name in ("trading_money", "risk_per_trade", "position_size",
                     "option_sizing"):
            assert name not in source, f"{name} in {path.name}"
    # The two modules that handle the money do not log at all.
    for path in (ROOT / "analysis" / "position_size.py",
                 ROOT / "ui" / "components" / "option_sizing.py"):
        source = path.read_text(encoding="utf-8")
        assert "get_logger" not in source and "import logging" not in source


# ------------------------------------------------ the Trade Plan tab section
def _app() -> None:
    """The options section as the chart page draws it, with one widget below.

    Session keys stand in for the page: ``sym`` is the stock opened, ``side``
    the plan's side and ``no_plan`` an interval that has no trade plan.
    """
    import streamlit as st

    from analysis.trade_plan import attach_trade_plan
    from ui.components.option_sizing import position_size_row, render_option_sizing

    supply = st.session_state.get("side") == "supply"
    zone = {"category": "supply" if supply else "demand",
            "zone_type": "RBD" if supply else "DBR", "proximal": 1300.0,
            "distal": 1320.0 if supply else 1280.0, "odd_score": 7.0,
            "is_fresh": True, "is_tradeable": True, "zone_strength": "Strong",
            "entry_recommendation": "Entry Type 1 (aggressive)"}
    result = {"current_price": 1310.0, "atr14": 20.0,
              "trend": "DOWN" if supply else "UP",
              "demand_zones": [] if supply else [zone],
              "supply_zones": [zone] if supply else []}
    if st.session_state.get("no_plan"):
        result["demand_zones"], result["supply_zones"] = [], []
    result = attach_trade_plan(result, "Daily", "1y")

    size = render_option_sizing(st.session_state.get("sym", "INFY"), result)
    st.text("row: " + position_size_row(size, False))
    st.text_input("below", key="below")


@pytest.fixture
def nse(monkeypatch):
    """Hand-made NSE answers, with a count of how often each was fetched."""
    calls = {"chain": 0, "lots": 0, "cached": False, "chain_ok": True}
    table = {"ok": True, "error": "", **lots_mod.parse_market_lots(LOTS_CSV)}

    def load_lot_sizes(cache_only=False, today=None):
        if cache_only:
            return table if calls["cached"] else {"ok": False, "lots": {}, "kinds": {}}
        calls["lots"] += 1
        calls["cached"] = True
        return table

    def fetch_option_chain(symbol):
        calls["chain"] += 1
        if not calls["chain_ok"]:
            return {"ok": False, "error": "NSE did not respond within 20s",
                    "expiries": [], "strikes": {}, "spot": None}
        return _chain()

    monkeypatch.setattr(sizing_ui, "load_lot_sizes", load_lot_sizes)
    monkeypatch.setattr(sizing_ui, "fetch_option_chain", fetch_option_chain)
    monkeypatch.setattr(sizing_ui, "get_current_ist_time",
                        lambda: dt.datetime(2027, 1, 20, 14, 30))
    # 10,00,000 x 2% = 20,000
    prefs_mod.save_preferences({"trading_money": 1000000.0,
                                "risk_per_trade_pct": 2.0})
    return calls


def _page(at: AppTest) -> str:
    """Everything the section printed, as one string."""
    parts = [m.value for m in at.markdown] + [c.value for c in at.caption]
    parts += [i.value for i in at.info] + [w.value for w in at.warning]
    return " ".join(parts)


def _row(at: AppTest) -> str:
    return at.text[0].value


def _load(at: AppTest) -> AppTest:
    return at.button[0].click().run()


def test_nothing_is_fetched_until_load_options_is_pressed(nse):
    at = AppTest.from_function(_app).run()
    assert not at.exception
    assert (nse["chain"], nse["lots"]) == (0, 0)
    assert at.button[0].label == "Load options"
    assert len(at.selectbox) == 0
    assert _row(at) == "row: Options: see the Trade Plan tab"
    assert "Nothing is fetched from NSE until you press Load options" in _page(at)

    at.text_input[0].set_value("typing elsewhere").run()    # an unrelated rerun
    assert (nse["chain"], nse["lots"]) == (0, 0)


def test_loaded_options_show_the_default_contract_and_its_size(nse):
    at = _load(AppTest.from_function(_app).run())
    assert not at.exception
    assert (nse["chain"], nse["lots"]) == (1, 1)

    # Defaults: February (34 days; January is only 5 away) and the 1300
    # strike (1310 is a tie between 1300 and 1320 -> the lower).
    expiry, strike = at.selectbox
    assert (expiry.value, strike.value) == (FEB, 1300.0)
    assert strike.label == "Strike (CE)"                     # demand -> call

    page = _page(at)
    #   premium 40.00 (ask) x lot 500 (FEB-27) = 20,000 a lot
    #   limit 10,00,000 x 2% = 20,000  ->  floor(20000 / 20000) = 1 lot
    assert "INFY 23 Feb 2027 1300 CE" in page
    assert "\u20b940.00 \u00b7 Ask price" in page
    assert "500 (FEB-27, NSE market-lot file)" in page
    assert page.count("\u20b920,000") >= 3       # cost per lot, limit, total cost
    assert "(2% of your trading money)" in page
    assert ">1 lot<" in page
    assert "per lot" in page and "For information only" in page
    assert "charges are not included" in page
    assert "Check it again when the stock reaches the entry" in page
    assert "physically settled" not in page                  # 34 days away
    assert "Calculated from your own settings, not a recommendation." in page
    assert _row(at) == "row: 1 lot of 1300 CE (23 Feb)"
    assert "Press Load options again to refresh the premium" in page

    # A rerun for any other reason does not fetch again.
    at.text_input[0].set_value("x").run()
    assert (nse["chain"], nse["lots"]) == (1, 1)


def test_changing_the_expiry_changes_the_lot_size(nse):
    at = _load(AppTest.from_function(_app).run())
    at.selectbox[0].select(JAN).run()
    assert not at.exception
    page = _page(at)
    #   January: premium 25.00 x lot 400 (JAN-27) = 10,000 a lot
    #   floor(20000 / 10000) = 2 lots, total 20,000
    assert "INFY 25 Jan 2027 1300 CE" in page
    assert "400 (JAN-27, NSE market-lot file)" in page
    assert ">2 lots<" in page and "for 2 lots" in page
    assert "physically settled" in page                      # 5 days away
    assert _row(at) == "row: 2 lots of 1300 CE (25 Jan)"
    assert nse["chain"] == 1                                 # no refetch


def test_last_traded_price_is_labelled_and_missing_iv_is_said(nse):
    at = _load(AppTest.from_function(_app).run())
    at.selectbox[1].select(1320.0).run()        # February 1320 CE: no ask, no IV
    page = _page(at)
    #   31.00 (last traded) x 500 = 15,500 a lot -> floor(20000 / 15500) = 1
    assert "\u20b931.00 \u00b7 Last traded price (no ask quoted)" in page
    assert "\u20b915,500" in page and ">1 lot<" in page
    assert "Not available: NSE shows no implied volatility" in page


def test_a_supply_plan_is_sized_as_a_put(nse):
    at = AppTest.from_function(_app)
    at.session_state["side"] = "supply"
    at = _load(at.run())
    assert at.selectbox[1].label == "Strike (PE)"
    assert "INFY 23 Feb 2027 1300 PE" in _page(at)
    assert "A supply plan is sized as a bought put (PE)" in _page(at)


def test_picks_survive_a_run_that_does_not_draw_the_section(nse):
    at = _load(AppTest.from_function(_app).run())
    at.selectbox[0].select(MAR).run()
    at.selectbox[1].select(1280.0).run()
    assert "INFY 30 Mar 2027 1280 CE" in _page(at)

    # An interval with no trade plan: the selectors are not drawn at all,
    # which is when Streamlit throws their own state away (Gotcha 29).
    at.session_state["no_plan"] = True
    at.run()
    assert len(at.selectbox) == 0
    assert "nothing to size" in _page(at)

    at.session_state["no_plan"] = False
    at.run()
    assert not at.exception
    assert (at.selectbox[0].value, at.selectbox[1].value) == (MAR, 1280.0)
    assert "INFY 30 Mar 2027 1280 CE" in _page(at)
    assert nse["chain"] == 1


def test_opening_another_stock_clears_the_loaded_chain(nse):
    at = _load(AppTest.from_function(_app).run())
    assert "INFY 23 Feb 2027 1300 CE" in _page(at)

    at.session_state["sym"] = "M&M"
    at.run()
    assert not at.exception
    assert at.button[0].label == "Load options"              # nothing loaded
    assert len(at.selectbox) == 0
    assert "INFY" not in _page(at)
    assert _row(at) == "row: Options: see the Trade Plan tab"
    assert nse["chain"] == 1                                 # and not fetched


def test_a_stock_without_listed_options_says_so(nse):
    # Today's lot table is already on disk and has no such symbol.
    nse["cached"] = True
    at = AppTest.from_function(_app)
    at.session_state["sym"] = "ZOMATO"
    at.run()
    assert not at.exception
    assert "ZOMATO has no listed options" in _page(at)
    assert len(at.button) == 0 and nse["chain"] == 0

    # Found out only on loading: the chain is not asked for at all.
    nse["cached"] = False
    at = AppTest.from_function(_app)
    at.session_state["sym"] = "ZOMATO"
    at = _load(at.run())
    assert "ZOMATO has no listed options" in _page(at)
    assert (nse["lots"], nse["chain"]) == (1, 0)

    # An index is a different product.
    at = AppTest.from_function(_app)
    at.session_state["sym"] = "NIFTY"
    at.run()
    assert "NIFTY is an index" in _page(at)


def test_money_not_set_shows_the_reason_and_no_lots(nse):
    prefs_mod.save_preferences({"trading_money": None})
    at = _load(AppTest.from_function(_app).run())
    page = _page(at)
    assert "Trading money is not set" in page
    assert ">No size<" in page and ">Not set<" in page
    assert "\u20b920,000" in page                   # cost per lot is still shown
    assert _row(at) == "row: Options: see the Trade Plan tab"


def test_a_failed_chain_gives_a_warning_and_no_size(nse):
    nse["chain_ok"] = False
    at = _load(AppTest.from_function(_app).run())
    assert not at.exception
    assert "could not be loaded: NSE did not respond within 20s" in _page(at)
    assert len(at.selectbox) == 0
    assert _row(at) == "row: Options: see the Trade Plan tab"


def test_position_size_row_text():
    assert sizing_ui.position_size_row(None, False) == "Options: see the Trade Plan tab"
    assert sizing_ui.position_size_row(None, True) == "Options: see below"
    assert sizing_ui.position_size_row(_size(money=None), False) == (
        "Options: see the Trade Plan tab")
    assert sizing_ui.position_size_row(_size(), True) == "1 lot of 1300 CE (23 Feb)"
    assert sizing_ui.position_size_row(_size(record={"ask": 60.0}), False) == (
        "0 lots: too big for your limit")


# ------------------------------------------------- the result at Target 1
# The M&M example: entry 3,407.87, Target 1 3,542.95, IV 24%, 25 days left,
# 200 shares a lot. Limit 5,00,000 x 2% = 10,000.
_MM_PLAN = {"ok": True, "category": "demand", "entry": 3407.87,
            "stop_loss": 3340.33, "target1": 3542.95}
_MM_TODAY = dt.date(2026, 12, 31)
_MM_EXPIRY = dt.date(2027, 1, 25)       # 25 days away


def _mm(strike: float, ask: float, **over) -> dict:
    """size_position on one M&M call; override any input by name."""
    inputs = dict(symbol="M&M", money=500000, risk_pct=2.0, plan=_MM_PLAN,
                  option_type="CE", strike=strike, expiry=_MM_EXPIRY,
                  record={"ask": ask, "iv": 24.0}, lot_size=200, today=_MM_TODAY)
    return ps.size_position(**{**inputs, **over})


def test_a_call_and_a_put_gain_when_target_1_is_hit_the_same_day():
    # Demand plan: entry 1302, Target 1 = 1302 + 2 x 24 = 1350. The stock
    # RISES 48, so the call is worth more: 44.59 -> 75.57 = +30.98 a share.
    call = ps.estimated_result_at_target("CE", 1300.0, 25.0, 34, 1302.0, 1350.0)
    assert call["available"]
    same_day = call["cases"][0]
    assert (same_day["days_later"], same_day["days_left"]) == (0, 34)
    assert call["value_at_entry"] == pytest.approx(44.59, abs=0.01)
    assert same_day["value_at_target"] == pytest.approx(75.57, abs=0.01)
    assert same_day["result_per_share"] == pytest.approx(30.98, abs=0.01)

    # Supply plan: entry 1298, Target 1 = 1298 - 48 = 1250. The stock FALLS
    # 48, so the put is worth more: 36.56 -> 63.35 = +26.80 a share.
    put = ps.estimated_result_at_target("PE", 1300.0, 25.0, 34, 1298.0, 1250.0)
    assert put["cases"][0]["result_per_share"] == pytest.approx(26.80, abs=0.01)

    for est in (call, put):
        assert [c["label"] for c in est["cases"]] == [
            "same day", "after 10 days", "after 20 days"]
        assert [c["days_left"] for c in est["cases"]] == [34, 24, 14]
        results = [c["result_per_share"] for c in est["cases"]]
        # A 48-point move cannot earn an option more than 48 points, and a
        # later arrival earns less: time value has drained on the way.
        assert 0 < results[2] < results[1] < results[0] < 48.0

    # The WRONG option for the move loses: a put when the stock rises.
    wrong = ps.estimated_result_at_target("PE", 1300.0, 25.0, 34, 1302.0, 1350.0)
    assert wrong["cases"][0]["result_per_share"] < 0


def test_a_far_strike_can_lose_at_target_1_when_it_arrives_late():
    # 3600 call. Value a share with the stock at the entry, 25 days: 26.27.
    #   same day       (25 left)  70.25 - 26.27 = +43.98  x 200 = +8,795
    #   after 10 days  (15 left)  48.07 - 26.27 = +21.80  x 200 = +4,360
    #   after 20 days  ( 5 left)  18.71 - 26.27 =  -7.56  x 200 = -1,512
    far = _mm(3600.0, 38.05)
    target = far["target"]
    assert target["value_at_entry"] == pytest.approx(26.27, abs=0.01)
    assert [c["days_left"] for c in target["cases"]] == [25, 15, 5]
    assert [c["result_per_lot"] for c in target["cases"]] == pytest.approx(
        [8795, 4360, -1512], abs=1)
    assert far["target_warning"] is True
    assert ps.TARGET_LOSS_WARNING == (
        "This option could lose money even if the stock reaches Target 1.")

    # The baseline is the estimated value at the ENTRY (26.27), not the
    # premium paid today (38.05), and the caption says so.
    assert "at the entry (26.27 a share), not today's premium" in target["assumptions"]
    assert "IV of 24.0%" in target["assumptions"]
    assert "25 days to expiry" in target["assumptions"]
    assert "6.5%" in target["assumptions"]            # INTEREST_RATE, stated
    assert "left out" not in target["assumptions"]    # nothing was skipped

    # The near 3450 call gains in every case (+15,804 / +11,552 / +6,313) ...
    near = _mm(3450.0, 95.75)
    assert [c["result_per_lot"] for c in near["target"]["cases"]] == pytest.approx(
        [15804, 11552, 6313], abs=1)
    # ... and its break-even is worked out from its value at the ENTRY
    # (72.98 at IV 24%), not from today's ask: 3450 + 72.98 = 3522.98, inside
    # Target 1 (3542.95). Nothing loses, so nothing is warned about.
    assert near["breakeven"] == pytest.approx(3522.98, abs=0.01)
    assert not near["breakeven_beyond_target"] and not near["target_warning"]


def test_cases_at_or_past_expiry_are_skipped():
    def later(days: int) -> dict:
        return ps.estimated_result_at_target("CE", 1300.0, 25.0, days, 1302.0, 1350.0)

    # 34 days: all three cases (34, 24 and 14 days left).
    assert later(34)["skipped"] == []
    # 15 days: after 20 days the option has expired.
    fifteen = later(15)
    assert [c["days_later"] for c in fifteen["cases"]] == [0, 10]
    assert [c["days_left"] for c in fifteen["cases"]] == [15, 5]
    assert fifteen["skipped"] == [20]
    assert "Cases on or after the expiry day are left out." in fifteen["assumptions"]
    # 10 days: "after 10 days" IS expiry day, so it is skipped too.
    ten = later(10)
    assert [c["days_later"] for c in ten["cases"]] == [0]
    assert ten["skipped"] == [10, 20]
    # 1 day: only the same day is left.
    assert [c["days_later"] for c in later(1)["cases"]] == [0]
    # Expiry day itself: every case is at or past expiry.
    today = later(0)
    assert today["available"] is False
    assert today["reason"] == "Not available: this option expires today."


def test_result_at_target_is_not_available_without_iv():
    for iv in (None, 0, 0.0):
        est = ps.estimated_result_at_target("CE", 1300.0, iv, 34, 1302.0, 1350.0)
        assert est["available"] is False
        assert est["reason"].startswith("Not available: NSE shows no implied")
    size = _size(record={"ask": 20.0, "iv": None})
    assert size["ok"] and size["target"]["available"] is False
    # With no IV the break-even falls back to today's premium and says so:
    # 1300 + 20 = 1320, inside Target 1 (1350).
    assert size["breakeven_basis"] == "premium"
    assert size["breakeven"] == 1320.0 and size["target_warning"] is False
    # Without a plan there is neither a target nor a warning.
    no_plan = _size(plan=None)
    assert no_plan["target"]["available"] is False
    assert no_plan["target1"] is None and no_plan["target_warning"] is False


def test_break_even_at_expiry_for_a_call_and_a_put():
    assert ps.breakeven_at_expiry("CE", 1300.0, 20.0) == 1320.0     # 1300 + 20
    assert ps.breakeven_at_expiry("PE", 1300.0, 20.0) == 1280.0     # 1300 - 20
    assert ps.breakeven_at_expiry("CE", 1300.0, None) is None
    assert ps.breakeven_at_expiry("CE", 1300.0, 0) is None

    # Beyond Target 1 means ABOVE it for a call and BELOW it for a put.
    # Exactly at the target is not beyond it.
    assert ps.breakeven_beyond_target("CE", 1360.0, 1350.0) is True
    assert ps.breakeven_beyond_target("CE", 1350.0, 1350.0) is False
    assert ps.breakeven_beyond_target("CE", 1320.0, 1350.0) is False
    assert ps.breakeven_beyond_target("PE", 1240.0, 1250.0) is True
    assert ps.breakeven_beyond_target("PE", 1250.0, 1250.0) is False
    assert ps.breakeven_beyond_target("PE", 1280.0, 1250.0) is False
    assert ps.breakeven_beyond_target("CE", None, 1350.0) is False


def test_break_even_is_worked_out_from_the_value_at_the_entry():
    # The plan buys when the stock reaches the entry, so the break-even uses
    # the option's estimated value THERE, not today's ask.
    #
    # M&M 3450 CE, IV 24.63%: value at the entry (3,407.87, 25 days) = 75.21
    #   3450 + 75.21 = 3525.21, inside Target 1 (3542.95)  -> no warning
    #   (today's ask of 103.95 would have said 3553.95, beyond the target)
    near = _mm(3450.0, 103.95, record={"ask": 103.95, "iv": 24.63})
    assert near["breakeven_basis"] == "entry"
    assert near["breakeven_cost"] == pytest.approx(75.21, abs=0.01)
    assert near["breakeven"] == pytest.approx(3525.21, abs=0.01)
    assert near["breakeven_cost"] == pytest.approx(near["target"]["value_at_entry"])
    assert not near["breakeven_beyond_target"] and not near["target_warning"]

    # M&M 3600 CE, IV 24.48%: value at the entry = 27.55
    #   3600 + 27.55 = 3627.55, beyond Target 1 (3542.95)  -> warning
    far = _mm(3600.0, 42.95, record={"ask": 42.95, "iv": 24.48})
    assert far["breakeven_basis"] == "entry"
    assert far["breakeven"] == pytest.approx(3627.55, abs=0.01)
    assert far["breakeven_beyond_target"] and far["target_warning"]

    # The ask does not move the break-even any more: only the lots.
    dear = _mm(3450.0, 250.0, record={"ask": 250.0, "iv": 24.63})
    assert dear["breakeven"] == near["breakeven"] and not dear["target_warning"]

    # A put, supply plan: entry 1298, Target 1 = 1298 - 2 x 24 = 1250, IV 25%,
    # 34 days. Beyond means BELOW the target for a put.
    put = dict(plan=_plan("supply"), option_type="PE")
    #   1300 PE: value at the entry 36.56 -> 1300 - 36.56 = 1263.44 (inside)
    atm = _size(record={"ask": 30.0, "iv": 25.0}, **put)
    assert atm["target1"] == 1250.0 and atm["breakeven_basis"] == "entry"
    assert atm["breakeven"] == pytest.approx(1263.44, abs=0.01)
    assert not atm["breakeven_beyond_target"] and not atm["target_warning"]
    #   1260 PE: value at the entry 20.19 -> 1260 - 20.19 = 1239.81 (beyond)
    far_put = _size(strike=1260.0, record={"ask": 15.0, "iv": 25.0}, **put)
    assert far_put["breakeven"] == pytest.approx(1239.81, abs=0.01)
    assert far_put["breakeven_beyond_target"] and far_put["target_warning"]


def test_break_even_falls_back_to_todays_premium_without_iv():
    # No IV, no estimated value at the entry: today's premium stands in, and
    # ``breakeven_basis`` says so. Call, Target 1 = 1350.
    cheap = _size(record={"ask": 20.0, "iv": None})          # 1300 + 20 = 1320
    assert (cheap["breakeven_basis"], cheap["breakeven_cost"]) == ("premium", 20.0)
    assert cheap["breakeven"] == 1320.0 and not cheap["target_warning"]
    dear = _size(record={"ask": 60.0, "iv": None})           # 1300 + 60 = 1360
    assert dear["breakeven"] == 1360.0 and dear["target_warning"]
    # With no ask either, the last traded price is the premium: 1300 + 19.50.
    last = _size(record={"ask": 0, "ltp": 19.5, "iv": 0})
    assert last["breakeven_basis"] == "premium" and last["breakeven"] == 1319.5
    # Put, Target 1 = 1250: 1300 - 20 = 1280 (inside), 1300 - 60 = 1240 (beyond).
    put = dict(plan=_plan("supply"), option_type="PE")
    assert _size(record={"ask": 20.0, "iv": None}, **put)["breakeven"] == 1280.0
    dear_put = _size(record={"ask": 60.0, "iv": None}, **put)
    assert dear_put["breakeven"] == 1240.0 and dear_put["target_warning"]
    # Neither an IV nor a price: no break-even at all.
    nothing = _size(record={"ask": 0, "ltp": 0, "iv": None})
    assert nothing["breakeven"] is None and not nothing["target_warning"]
    # No plan, no entry to buy at: today's premium, and never a warning.
    no_plan = _size(plan=None)
    assert no_plan["breakeven_basis"] == "premium" and no_plan["breakeven"] == 1320.0
    assert not no_plan["target_warning"]


def test_the_target_estimate_never_changes_the_lots():
    #   38.05 x 200 = 7,610 a lot;  floor(10,000 / 7,610) = 1 lot
    warned = _mm(3600.0, 38.05)
    silent = _mm(3600.0, 38.05, record={"ask": 38.05, "iv": None})
    assert warned["target_warning"] and not silent["target"]["available"]
    assert warned["lots"] == silent["lots"] == 1
    assert warned["total_cost"] == silent["total_cost"] == 7610.0

    #   15,00,000 x 2% = 30,000;  floor(30,000 / 7,610) = 3 lots
    three = _mm(3600.0, 38.05, money=1500000)
    assert three["lots"] == 3
    for case in three["target"]["cases"]:
        assert case["result_per_lot"] == pytest.approx(case["result_per_share"] * 200)
        assert case["result_total"] == pytest.approx(case["result_per_lot"] * 3)

    #   95.75 x 200 = 19,150 a lot, more than 10,000: still 0 lots, whatever
    #   the estimate says the option might gain.
    near = _mm(3450.0, 95.75)
    assert near["lots"] == 0 and near["headline"] == "0 lots: too big for your limit"
    assert all(c["result_total"] == 0 for c in near["target"]["cases"])


def _markdown_with(at: AppTest, text: str) -> str:
    """The one row whose HTML contains *text*."""
    rows = [m.value for m in at.markdown if text in m.value]
    assert len(rows) == 1, rows
    return rows[0]


def test_the_page_shows_the_result_at_target_1_and_the_break_even(nse):
    at = _load(AppTest.from_function(_app).run())
    assert not at.exception
    page = _page(at)
    # Default contract: February 1300 CE, ask 40, IV 25%, 34 days, lot 500.
    # Plan: entry 1302, Target 1 1350. Value at the entry 44.59 a share.
    #   same day       75.57 - 44.59 = +30.98  x 500 = +15,489
    #   after 10 days  68.59 - 44.59 = +24.00  x 500 = +11,999
    #   after 20 days  60.73 - 44.59 = +16.14  x 500 =  +8,068
    assert "+\u20b915,489 per lot" in _markdown_with(at, "Est. result at Target 1, same day")
    assert "+\u20b911,999 per lot" in _markdown_with(at, "Est. result at Target 1, after 10 days")
    late = _markdown_with(at, "Est. result at Target 1, after 20 days")
    assert "+\u20b98,068 per lot" in late
    assert "#B4791A" not in late                            # a gain: no warning colour
    #   break-even 1300 + 44.59 (value at the entry, not the 40.00 ask)
    #   = 1344.59, inside Target 1
    breakeven = _markdown_with(at, "Break-even at expiry (bought at the entry)")
    assert "1,344.59 (strike 1,300.00 + est. value at the entry 44.59)" in breakeven
    assert "beyond Target 1" not in page and "#B4791A" not in breakeven
    assert ps.TARGET_LOSS_WARNING not in page
    assert "if the stock reached Target 1 (1,350.00)" in page
    assert "at the entry (44.59 a share), not today's premium" in page
    assert ("Break-even at expiry is the strike plus the option's estimated "
            "value at the entry") in page
    assert "Today's premium is not used" in page
    # One lot, as before: none of this touched the size.
    assert ">1 lot<" in page and _row(at) == "row: 1 lot of 1300 CE (23 Feb)"

    # January is 5 days away: the later cases are past expiry and left out.
    at.selectbox[0].select(JAN).run()
    page = _page(at)
    assert "Est. result at Target 1, same day" in page
    assert "after 10 days" not in page and "after 20 days" not in page
    assert "Cases on or after the expiry day are left out." in page


def test_a_far_strike_shows_the_loss_and_the_warning(nse, monkeypatch):
    chain = _chain()
    chain["strikes"][(FEB.isoformat(), 1420.0, "CE")] = {
        "ask": 8.0, "ltp": 7.9, "iv": 25.0, "bid": 7.8, "oi": 1000, "volume": 100}
    monkeypatch.setattr(sizing_ui, "fetch_option_chain", lambda symbol: chain)
    at = _load(AppTest.from_function(_app).run())
    at.selectbox[1].select(1420.0).run()
    assert not at.exception
    page = _page(at)
    #   8.00 x 500 = 4,000 a lot;  floor(20,000 / 4,000) = 5 lots
    assert ">5 lots<" in page and _row(at) == "row: 5 lots of 1420 CE (23 Feb)"
    # Value at the entry 7.71 a share (34 days).
    #   same day       18.25 - 7.71 = +10.54  x 500 = +5,270   x 5 = +26,351
    #   after 20 days   5.84 - 7.71 =  -1.87  x 500 =   -934   x 5 =  -4,670
    gain = _markdown_with(at, "Est. result at Target 1, same day")
    assert "+\u20b95,270 per lot \u00b7 +\u20b926,351 for 5 lots" in gain
    assert "#B4791A" not in gain
    loss = _markdown_with(at, "Est. result at Target 1, after 20 days")
    assert "\u2212\u20b9934 per lot \u00b7 \u2212\u20b94,670 for 5 lots" in loss
    assert "#B4791A" in loss                                # the warning colour
    #   break-even 1420 + 7.71 (value at the entry) = 1427.71, past Target 1
    breakeven = _markdown_with(at, "Break-even at expiry (bought at the entry)")
    assert ("1,427.71 (strike 1,420.00 + est. value at the entry 7.71) "
            "\u00b7 beyond Target 1 of 1,350.00") in breakeven
    assert "#B4791A" in breakeven
    assert [w.value for w in at.warning] == [ps.TARGET_LOSS_WARNING]


def test_a_put_and_a_strike_without_iv_on_the_page(nse):
    # February 1320 CE: no ask, last traded 31.00, no IV. No estimate, so
    # the break-even falls back to today's premium and the label says so:
    # 1320 + 31 = 1351, 1.00 past Target 1.
    at = _load(AppTest.from_function(_app).run())
    at.selectbox[1].select(1320.0).run()
    row = _markdown_with(at, "Est. result at Target 1")
    assert "Not available: NSE shows no implied volatility" in row
    # (the row is HTML, so its apostrophes are escaped)
    fallback = _markdown_with(at, "Break-even at expiry (at today&#x27;s premium)")
    assert "1,351.00 (strike 1,320.00 + today&#x27;s premium 31.00)" in fallback
    assert "bought at the entry)" not in _page(at)
    assert "the strike plus TODAY'S premium" in _page(at)
    assert ps.TARGET_LOSS_WARNING in [w.value for w in at.warning]

    # Supply plan: February 1300 PE, value at the entry (1298) 36.56.
    # Break-even 1300 - 36.56 = 1263.44, above Target 1 (1250), so the put
    # pays back before the target.
    at = AppTest.from_function(_app)
    at.session_state["side"] = "supply"
    at = _load(at.run())
    page = _page(at)
    assert ("1,263.44 (strike 1,300.00 \u2212 est. value at the entry 36.56)"
            in page)
    assert ("Break-even at expiry is the strike minus the option's estimated "
            "value at the entry") in page
    assert "if the stock reached Target 1 (1,250.00)" in page
    assert ps.TARGET_LOSS_WARNING not in page
