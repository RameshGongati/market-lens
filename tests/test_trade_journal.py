"""Trade journal for bought stock options.

Three layers are covered: the arithmetic (``analysis/trade_journal.py``,
pure), the ``journal_trades`` table (``storage/database.py``) and the two
places the user meets it (the "Add to journal" form on the Trade Plan tab and
the Trade Journal page), driven with Streamlit's AppTest.

Nothing here touches the network or a real file: the database, preferences,
credentials, caches and the lot-size cache all live in ``tmp_path``.

The standing example is the M&M 3600 call: 200 shares a lot, bought at 42.95.
    total paid = 42.95 x 200 x 1 lot = 8,590
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import logging
import re
import sqlite3
import sys
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import config.credentials as creds_mod  # noqa: E402
import config.preferences as prefs_mod  # noqa: E402
import data.nse_lot_sizes as lots_mod  # noqa: E402
import storage.database as db  # noqa: E402
import ui.components.option_sizing as sizing_ui  # noqa: E402
import ui.pages.trade_journal as journal_page  # noqa: E402
import utils.system_info as system_info  # noqa: E402
from analysis import position_size as ps  # noqa: E402
from analysis import trade_journal as tj  # noqa: E402
from analysis.trade_plan import attach_trade_plan  # noqa: E402

TODAY = dt.date(2027, 1, 20)
FEB = dt.date(2027, 2, 23)          # 34 days after TODAY


@pytest.fixture(autouse=True)
def _private_files(tmp_path, monkeypatch):
    """Every file the app writes lives in tmp_path, with a fresh database."""
    monkeypatch.setattr(db, "_APP_DIR", tmp_path)
    monkeypatch.setattr(db, "_DB_PATH", tmp_path / "market_lens.db")
    monkeypatch.setattr(prefs_mod, "_APP_DIR", tmp_path)
    monkeypatch.setattr(prefs_mod, "_PREFS_FILE", tmp_path / "user_preferences.json")
    monkeypatch.setattr(creds_mod, "_APP_DIR", tmp_path)
    monkeypatch.setattr(creds_mod, "_CREDS_FILE", tmp_path / "credentials.json")
    monkeypatch.setattr(creds_mod, "_KEY_FILE", tmp_path / ".key")
    monkeypatch.setattr(system_info, "APP_DIR", tmp_path)
    monkeypatch.setattr(lots_mod, "_DISK_CACHE", tmp_path / "lot_sizes")
    monkeypatch.setattr(journal_page, "get_current_ist_time",
                        lambda: dt.datetime(2027, 1, 20, 14, 30))
    db.init_db()


def _trade(**over) -> dict:
    """One open journal entry: the M&M 3600 call, 1 lot at 42.95."""
    trade = dict(
        source="plan", symbol="M&M", option_type="CE", strike=3600.0,
        expiry="2027-02-23", lot_size=200, entry_date="2027-01-04",
        price_paid=42.95, lots=1, is_practice=0, note="",
        plan_side="demand", zone_type="RBR", odd_score=7.0, timeframe="Daily",
        stock_entry=3407.87, stock_stop_loss=3340.33, stock_target1=3542.95,
        stock_target2=3610.49, premium_shown=42.95, premium_source="Ask price",
        suggested_lots=1, risk_pct=2.0, loss_limit=10000.0, over_limit=0,
        exit_date=None, exit_price=None, exit_reason=None, charges=None)
    return {**trade, **over}


def _closed(exit_price: float, charges=None, reason: str = "Target 1",
            exit_date: str = "2027-01-12", **over) -> dict:
    return _trade(exit_price=exit_price, charges=charges, exit_reason=reason,
                  exit_date=exit_date, **over)


# ----------------------------------------------------------- profit and loss
def test_profit_after_charges_and_as_a_percentage_of_the_premium():
    #   paid      42.95 x 200 x 1 =  8,590
    #   received  60.00 x 200 x 1 = 12,000
    #   profit    12,000 - 8,590 - 110 charges = +3,300
    #   percent   3,300 / 8,590 x 100 = 38.42%
    trade = _closed(60.0, charges=110.0)
    assert tj.total_paid(trade) == 8590.0
    assert tj.total_received(trade) == 12000.0
    assert tj.profit(trade) == 3300.0
    assert tj.profit_pct(trade) == pytest.approx(38.42, abs=0.01)
    # Blank charges count as 0:  12,000 - 8,590 = +3,410
    assert tj.profit(_closed(60.0)) == 3410.0
    # Lots multiply both sides:  3 lots -> (60.00 - 42.95) x 200 x 3 = +10,230
    assert tj.profit(_closed(60.0, lots=3)) == 10230.0


def test_a_loss_and_an_option_that_expired_worthless():
    #   received 20.00 x 200 = 4,000;  4,000 - 8,590 = -4,590;  -53.43%
    loss = _closed(20.0, reason="Stop loss")
    assert tj.profit(loss) == -4590.0
    assert tj.profit_pct(loss) == pytest.approx(-53.43, abs=0.01)
    # Expired worthless: price received 0, the whole premium is lost.
    #   0 - 8,590 = -8,590;  -100%
    worthless = _closed(0.0, reason="Expired")
    assert tj.total_received(worthless) == 0.0
    assert tj.profit(worthless) == -8590.0
    assert tj.profit_pct(worthless) == -100.0
    # Charges make it more than the premium:  -8,590 - 50 = -8,640;  -100.58%
    with_charges = _closed(0.0, charges=50.0, reason="Expired")
    assert tj.profit(with_charges) == -8640.0
    assert tj.profit_pct(with_charges) == pytest.approx(-100.58, abs=0.01)


def test_an_open_trade_has_no_result():
    trade = _trade()
    assert tj.is_open(trade) and tj.total_paid(trade) == 8590.0
    assert tj.total_received(trade) is None
    assert tj.profit(trade) is None and tj.profit_pct(trade) is None


def test_paise_stay_exact():
    # 0.05 x 3 lots of 1,355 shares: binary floats drift, whole paise do not.
    #   paid 13.15 x 1,355 x 3 = 53,454.75   received 13.20 x 4,065 = 53,658.00
    trade = _closed(13.20, price_paid=13.15, lot_size=1355, lots=3)
    assert tj.total_paid(trade) == 53454.75
    assert tj.profit(trade) == 203.25


# ------------------------------------------------------------------- summary
def _real_set() -> list[dict]:
    """Four closed real trades.

    A  M&M call, buy plan, ODD 7, Target 1:           +3,300   (60.00, charges 110)
    B  M&M call, buy plan, ODD 7, Stop loss:          -4,590   (20.00)
    C  put, sell plan, ODD 6, Took profit early:      +1,000
         paid 10.00 x 1,000 x 2 = 20,000; received 10.50 x 2,000 = 21,000
    D  by hand, no plan, no score, Other:                  0
         paid 5.00 x 100 = 500; received 5.00 x 100 = 500
    """
    return [
        _closed(60.0, charges=110.0),
        _closed(20.0, reason="Stop loss"),
        _closed(10.5, reason="Took profit early", symbol="UPL", option_type="PE",
                strike=440.0, lot_size=1000, lots=2, price_paid=10.0,
                plan_side="supply", zone_type="DBD", odd_score=6.0),
        _closed(5.0, reason="Other", symbol="XYZ", source="manual", lot_size=100,
                price_paid=5.0, plan_side="", zone_type="", odd_score=None),
    ]


def test_win_rate_averages_and_totals():
    summary = tj.summarise(_real_set())
    #   closed 4: 2 wins, 1 loss, 1 level  ->  win rate 2 / 4 = 50%
    assert (summary["closed"], summary["wins"], summary["losses"],
            summary["flat"]) == (4, 2, 1, 1)
    assert summary["win_rate"] == 50.0
    #   average win  (3,300 + 1,000) / 2 = 2,150;  average loss -4,590 / 1
    assert summary["average_win"] == 2150.0
    assert summary["average_loss"] == -4590.0
    #   total 3,300 - 4,590 + 1,000 + 0 = -290
    assert summary["total"] == -290.0
    assert summary["open"] == 0 and summary["practice"] is False


def test_results_by_exit_reason_by_plan_and_by_odd_score():
    summary = tj.summarise(_real_set())
    # Exit reasons in the order the page lists them, only those that occur.
    assert [(g["label"], g["trades"], g["total"]) for g in summary["by_reason"]] == [
        ("Target 1", 1, 3300.0), ("Stop loss", 1, -4590.0),
        ("Took profit early", 1, 1000.0), ("Other", 1, 0.0)]
    # Buy plan: A and B -> 1 win of 2 = 50%, total -1,290, average -645.
    buy, sell, none = summary["by_plan"]
    assert (buy["label"], buy["trades"], buy["wins"], buy["win_rate"],
            buy["total"], buy["average"]) == ("Buy plan", 2, 1, 50.0, -1290.0, -645.0)
    assert (sell["label"], sell["trades"], sell["win_rate"], sell["total"]) == (
        "Sell plan", 1, 100.0, 1000.0)
    assert (none["label"], none["trades"], none["win_rate"], none["total"]) == (
        "No plan", 1, 0.0, 0.0)
    # Highest ODD score first, entries without a score last.
    assert [(g["label"], g["trades"], g["total"]) for g in summary["by_odd"]] == [
        ("ODD 7", 2, -1290.0), ("ODD 6", 1, 1000.0), ("No score", 1, 0.0)]


def test_zero_closed_trades_give_no_errors():
    for trades in ([], [_trade()], [_trade(), _trade(is_practice=1)]):
        summary = tj.summarise(trades)
        assert summary["closed"] == 0 and summary["total"] == 0.0
        assert summary["win_rate"] is None
        assert summary["average_win"] is None and summary["average_loss"] is None
        assert summary["by_reason"] == summary["by_plan"] == summary["by_odd"] == []
        assert summary["note"] == "Too few trades to judge yet"
    assert tj.summarise([_trade()])["open"] == 1
    # All wins: no average loss, and nothing divides by zero.
    only_wins = tj.summarise([_closed(60.0)])
    assert only_wins["win_rate"] == 100.0 and only_wins["average_loss"] is None


def test_fewer_than_twenty_closed_trades_is_too_few_to_judge():
    nineteen = tj.summarise([_closed(60.0)] * 19)
    assert nineteen["enough"] is False
    assert nineteen["note"] == tj.TOO_FEW_TRADES == "Too few trades to judge yet"
    twenty = tj.summarise([_closed(60.0)] * 20)
    assert twenty["enough"] is True and twenty["note"] == ""
    # Open trades do not count towards the twenty.
    assert tj.summarise([_closed(60.0)] * 19 + [_trade()])["enough"] is False


def test_practice_trades_never_affect_real_totals():
    real = _real_set()
    # A practice disaster and a practice windfall:
    #   expired worthless: -8,590      sold at 100.00: 20,000 - 8,590 = +11,410
    practice = [_closed(0.0, reason="Expired", is_practice=1),
                _closed(100.0, is_practice=1), _trade(is_practice=1)]
    mixed = real + practice

    assert tj.summarise(mixed, practice=False) == tj.summarise(real, practice=False)
    assert tj.summarise(mixed, practice=False)["total"] == -290.0

    only_practice = tj.summarise(mixed, practice=True)
    assert only_practice == tj.summarise(practice, practice=True)
    assert (only_practice["closed"], only_practice["open"]) == (2, 1)
    assert only_practice["total"] == -8590.0 + 11410.0      # +2,820
    assert only_practice["win_rate"] == 50.0
    # The two kinds partition the journal: nothing is counted twice or lost.
    assert len(tj.of_kind(mixed, False)) + len(tj.of_kind(mixed, True)) == len(mixed)


# ------------------------------------------------------------------ checking
def test_an_empty_price_or_reason_is_not_an_exit_and_a_typed_zero_is():
    trade = _trade()
    day = dt.date(2027, 1, 12)
    missing_price = ("Type the price received per share (0 if the option "
                     "expired worthless).")
    missing_reason = "Choose the reason the trade was closed."
    # An empty price is MISSING, not 0: nothing was typed.
    for empty in (None, ""):
        assert tj.exit_errors(trade, exit_price=empty, exit_date=day,
                              exit_reason="Target 1") == [missing_price]
    # An empty reason is refused too, whatever the price.
    for empty in (None, ""):
        assert tj.exit_errors(trade, exit_price=60.0, exit_date=day,
                              exit_reason=empty) == [missing_reason]
    # The form as it opens, with both empty: both are asked for.
    assert tj.exit_errors(trade, exit_price=None, exit_date=day,
                          exit_reason=None) == [missing_price, missing_reason]
    # A typed 0 is an answer: the option expired worthless.
    for zero in (0, 0.0, "0"):
        assert tj.exit_errors(trade, exit_price=zero, exit_date=day,
                              exit_reason="Expired") == []


def test_an_exit_date_before_the_entry_date_is_refused():
    trade = _trade(entry_date="2027-01-04")
    ok = dict(exit_price=60.0, exit_reason="Target 1", charges=None)
    errors = tj.exit_errors(trade, exit_date=dt.date(2027, 1, 3), **ok)
    assert errors == ["The exit date (03 Jan 2027) is before the entry date "
                      "(04 Jan 2027)."]
    # The same day and any later day are fine.
    assert tj.exit_errors(trade, exit_date=dt.date(2027, 1, 4), **ok) == []
    assert tj.exit_errors(trade, exit_date="2027-01-12", **ok) == []


def test_exit_price_reason_and_charges_are_checked():
    trade = _trade()
    day = dt.date(2027, 1, 12)
    # 0 is allowed (expired worthless); below 0 is not.
    assert tj.exit_errors(trade, exit_price=0.0, exit_date=day,
                          exit_reason="Expired") == []
    assert tj.exit_errors(trade, exit_price=-1.0, exit_date=day,
                          exit_reason="Expired") == [
        "The price received must be 0 or more."]
    assert tj.exit_errors(trade, exit_price=None, exit_date=None,
                          exit_reason="Because") == [
        "Type the price received per share (0 if the option expired worthless).",
        "The exit date is missing.", "Choose the reason the trade was closed."]
    assert tj.exit_errors(trade, exit_price=1.0, exit_date=day,
                          exit_reason="Other", charges=-5) == [
        "Total charges must be 0 or more."]
    assert tj.EXIT_REASONS == ("Target 1", "Target 2", "Stop loss",
                               "Took profit early", "Cut early", "Expired", "Other")
    # Blank charges are stored as 0.
    assert tj.exit_fields(exit_price=60, exit_date=day, exit_reason="Target 1") == {
        "exit_price": 60.0, "exit_date": "2027-01-12", "exit_reason": "Target 1",
        "charges": 0.0}


def test_an_entry_is_checked_before_it_is_saved():
    assert tj.entry_errors(_trade()) == []
    bad = _trade(symbol=" ", option_type="XX", strike=0, expiry=None, lot_size=0,
                 price_paid=0, lots=0, entry_date=None)
    assert len(tj.entry_errors(bad)) == 8
    assert tj.entry_errors(_trade(lot_size=None)) == ["The lot size must be at least 1."]


def test_over_the_limit_is_decided_to_the_paisa():
    #   limit 10,000.  50.00 x 200 x 1 = 10,000 exactly: not over.
    assert tj.is_over_limit(50.00, 200, 1, 10000.0) is False
    #   50.05 x 200 = 10,010: over.
    assert tj.is_over_limit(50.05, 200, 1, 10000.0) is True
    #   two lots of the 42.95 call: 17,180 against 10,000: over.
    assert tj.is_over_limit(42.95, 200, 2, 10000.0) is True
    # No limit recorded: nothing to be over.
    assert tj.is_over_limit(42.95, 200, 99, None) is False


def test_the_expiry_caution_is_for_open_trades_within_seven_days():
    def caution(expiry: str, **over) -> str:
        return tj.expiry_caution(_trade(expiry=expiry, **over), TODAY)

    assert caution("2027-01-28") == ""                          # 8 days away
    assert caution("2027-01-27").startswith("Expires in 7 days.")
    assert caution("2027-01-21").startswith("Expires in 1 day.")
    assert caution("2027-01-20").startswith("Expires today.")
    assert "physically settled" in caution("2027-01-25")
    assert caution("2027-01-19").startswith("This contract has expired.")
    # A closed trade needs no caution, however near the expiry was.
    assert caution("2027-01-25", exit_date="2027-01-12", exit_price=1.0) == ""
    assert tj.days_to_expiry(_trade(expiry="2027-01-25"), TODAY) == 5


# -------------------------------------------------- an entry copies the plan
def _plan_and_size(money: float = 500000.0, risk_pct: float = 2.0):
    """A demand plan around 1,300 and the size of its February 1300 call.

    entry 1302, stop loss 1278, Target 1 1350, Target 2 1374 (ATR 20).
    ask 20.00 x lot 500 = 10,000 a lot; 5,00,000 x 2% = 10,000 -> 1 lot.
    """
    zone = {"category": "demand", "zone_type": "DBR", "proximal": 1300.0,
            "distal": 1280.0, "odd_score": 7.0, "is_fresh": True,
            "is_tradeable": True, "zone_strength": "Strong",
            "entry_recommendation": "Entry Type 1 (aggressive)"}
    plan = attach_trade_plan(
        {"current_price": 1310.0, "demand_zones": [zone], "supply_zones": [],
         "atr14": 20.0, "trend": "UP"}, "Daily", "1y")["trade_plan"]
    size = ps.size_position(
        symbol="INFY", money=money, risk_pct=risk_pct, plan=plan, option_type="CE",
        strike=1300.0, expiry=FEB, record={"ask": 20.0, "iv": 25.0},
        lot_size=500, today=TODAY)
    return plan, size


def test_an_entry_copies_the_plan_and_the_size():
    plan, size = _plan_and_size()
    prefill = tj.prefill_from_plan("INFY", plan, size)
    assert prefill == {
        "source": "plan", "symbol": "INFY", "option_type": "CE", "strike": 1300.0,
        "expiry": "2027-02-23", "lot_size": 500, "plan_side": "demand",
        "zone_type": "DBR", "odd_score": 7.0, "timeframe": "Daily",
        "stock_entry": 1302.0, "stock_stop_loss": 1278.0,
        "stock_target1": 1350.0, "stock_target2": 1374.0,
        "premium_shown": 20.0, "premium_source": "Ask price",
        "suggested_lots": 1, "risk_pct": 2.0, "loss_limit": 10000.0}

    # Bought at 20.50 instead of the 20.00 shown:
    #   20.50 x 500 x 1 = 10,250, over the 10,000 limit. Saved, and marked.
    trade = tj.new_trade(prefill, price_paid=20.5, lots=1, entry_date=TODAY,
                         is_practice=False, note="  filled late  ")
    assert tj.entry_errors(trade) == []
    assert (trade["price_paid"], trade["lots"], trade["entry_date"]) == (
        20.5, 1, "2027-01-20")
    assert trade["over_limit"] == 1 and trade["note"] == "filled late"
    assert trade["is_practice"] == 0 and tj.is_open(trade)
    # At the price shown it is exactly the limit: not over.
    assert tj.new_trade(prefill, price_paid=20.0, lots=1,
                        entry_date=TODAY)["over_limit"] == 0

    # The copy is a copy: changing the plan afterwards changes nothing.
    plan["entry"], plan["target1"], size["limit"] = 1.0, 2.0, 3.0
    assert (trade["stock_entry"], trade["stock_target1"], trade["loss_limit"]) == (
        1302.0, 1350.0, 10000.0)


# ----------------------------------------------------------------------- CSV
def test_the_csv_has_the_right_columns():
    rows = _real_set() + [_trade(note="still open, a \"quoted\" note")]
    for number, row in enumerate(rows, start=1):
        row["id"] = number
    text = tj.csv_text(rows)
    parsed = list(csv.reader(io.StringIO(text)))
    assert parsed[0] == tj.CSV_COLUMNS == [
        "ID", "Practice", "Source", "Symbol", "Option", "Strike", "Expiry",
        "Lot size", "Bought on", "Price paid", "Lots", "Total paid",
        "Suggested lots", "Premium shown", "Premium source", "Loss limit",
        "Risk %", "Over limit", "Plan", "Zone type", "ODD score", "Timeframe",
        "Stock entry", "Stock stop loss", "Target 1", "Target 2", "Status",
        "Sold on", "Price received", "Total received", "Exit reason", "Charges",
        "Profit or loss", "Profit or loss %", "Note"]
    assert len(parsed) == 6 and all(len(row) == 35 for row in parsed)

    first = dict(zip(parsed[0], parsed[1]))          # trade A: +3,300
    assert first["Symbol"] == "M&M" and first["Option"] == "CE"
    assert (first["Price paid"], first["Lots"], first["Total paid"]) == (
        "42.95", "1", "8590.00")
    assert (first["Status"], first["Price received"], first["Total received"],
            first["Charges"]) == ("Closed", "60.00", "12000.00", "110.00")
    assert (first["Profit or loss"], first["Profit or loss %"]) == ("3300.00", "38.42")
    assert (first["Plan"], first["ODD score"], first["Loss limit"]) == (
        "Buy plan", "7.0", "10000.00")

    still_open = dict(zip(parsed[0], parsed[5]))
    assert still_open["Status"] == "Open" and still_open["Profit or loss"] == ""
    assert still_open["Sold on"] == "" and still_open["Total received"] == ""
    assert still_open["Note"] == 'still open, a "quoted" note'
    by_hand = dict(zip(parsed[0], parsed[4]))
    assert (by_hand["Source"], by_hand["Plan"], by_hand["ODD score"]) == (
        "By hand", "No plan", "")
    # No trades: the header alone.
    assert tj.csv_text([]).strip().split(",") == tj.CSV_COLUMNS


# ------------------------------------------------------------------ database
def test_a_trade_is_saved_read_changed_and_deleted():
    trade_id, created = db.add_journal_trade(_trade())
    assert created and trade_id == 1
    stored = db.get_journal_trade(trade_id)
    for key, value in _trade().items():
        assert stored[key] == value, key
    assert stored["created_at"] and stored["updated_at"]

    assert db.update_journal_trade(trade_id, tj.exit_fields(
        exit_price=60.0, exit_date="2027-01-12", exit_reason="Target 1", charges=110))
    closed = db.get_journal_trade(trade_id)
    assert tj.profit(closed) == 3300.0
    # A stray key cannot reach the id, the token or the creation time.
    assert db.update_journal_trade(trade_id, {"id": 99, "created_at": "x"}) is False
    assert db.get_journal_trade(trade_id)["created_at"] == stored["created_at"]

    assert db.delete_journal_trade(trade_id) is True
    assert db.get_journal_trade(trade_id) is None
    assert db.delete_journal_trade(trade_id) is False
    assert db.get_journal_trades() == []


def test_a_double_save_is_prevented():
    first = db.add_journal_trade(_trade(), save_token="form-1")
    again = db.add_journal_trade(_trade(), save_token="form-1")
    assert first == (1, True)
    assert again == (1, False)                    # same row, nothing inserted
    assert len(db.get_journal_trades()) == 1
    # Another form is another trade, even an identical one.
    assert db.add_journal_trade(_trade(), save_token="form-2") == (2, True)
    assert len(db.get_journal_trades()) == 2


def test_the_journal_has_no_foreign_key_and_survives_deleting_the_watchlist():
    with db._get_conn() as conn:
        assert conn.execute("PRAGMA foreign_key_list(journal_trades)").fetchall() == []
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1   # enforced

    watchlist_id = db.create_watchlist("Swing")
    db.add_stock(watchlist_id, "M&M", "NSE")
    trade_id, _ = db.add_journal_trade(_trade())
    before = db.get_journal_trade(trade_id)

    db.delete_watchlist(watchlist_id)             # cascades through stocks
    assert db.get_all_watchlists() == [] and db.get_stocks(watchlist_id) == []
    assert db.get_journal_trade(trade_id) == before


def test_no_settings_clear_button_touches_the_journal():
    from ui.pages import settings as settings_page

    source = (ROOT / "ui" / "pages" / "settings.py").read_text(encoding="utf-8")
    # Every destructive button on the Settings page. A new one must be added
    # here, and to the calls below, before this test passes again.
    buttons = set(re.findall(r'st\.button\(\s*"((?:Clear|Reset|Delete|Remove)[^"]*)"',
                             source))
    assert buttons == {"Clear analysis history", "Clear stock notes",
                       "Clear cached data", "Clear credentials", "Reset to Defaults"}
    assert "journal" not in source.lower()

    watchlist_id = db.create_watchlist("Swing")
    stock_id = db.add_stock(watchlist_id, "M&M", "NSE")
    db.save_note(stock_id, "a note")
    prefs_mod.save_preferences({"trading_money": 500000.0})
    open_id, _ = db.add_journal_trade(_trade())
    closed_id, _ = db.add_journal_trade(_closed(60.0, charges=110.0, is_practice=1))
    before = db.get_journal_trades()
    assert len(before) == 2

    settings_page.clear_all_analysis_history()    # "Clear analysis history"
    settings_page.clear_all_notes()               # "Clear stock notes"
    settings_page.clear_caches()                  # "Clear cached data"
    settings_page.clear_credentials(source=None)  # "Clear credentials"
    settings_page.reset_preferences()             # "Reset to Defaults"

    assert db.get_notes(stock_id) == []           # the buttons did their own job
    assert prefs_mod.load_preferences()["trading_money"] is None
    assert db.get_journal_trades() == before
    assert tj.profit(db.get_journal_trade(closed_id)) == 3300.0
    assert tj.is_open(db.get_journal_trade(open_id))


def test_an_existing_database_without_the_table_upgrades_cleanly(tmp_path, monkeypatch):
    # A database as an older version left it: watchlists and stocks, with
    # rows, and no journal table.
    old = tmp_path / "old" / "market_lens.db"
    old.parent.mkdir()
    conn = sqlite3.connect(old)
    conn.executescript("""
        CREATE TABLE watchlists (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE stocks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            watchlist_id INTEGER NOT NULL REFERENCES watchlists(id) ON DELETE CASCADE,
            symbol TEXT NOT NULL, exchange TEXT NOT NULL DEFAULT 'NSE',
            added_at TEXT NOT NULL);
        INSERT INTO watchlists VALUES (1, 'Swing', '2026-01-01', '2026-01-01');
        INSERT INTO stocks VALUES (1, 1, 'INFY', 'NSE', '2026-01-01');
        INSERT INTO stocks VALUES (2, 1, 'M&M', 'NSE', '2026-01-02');
    """)
    conn.commit()
    conn.close()
    monkeypatch.setattr(db, "_APP_DIR", old.parent)
    monkeypatch.setattr(db, "_DB_PATH", old)

    db.init_db()                                  # the upgrade

    assert [w["name"] for w in db.get_all_watchlists()] == ["Swing"]
    assert [s["symbol"] for s in db.get_stocks(1)] == ["INFY", "M&M"]
    assert db.get_journal_trades() == []
    trade_id, created = db.add_journal_trade(_trade(), save_token="t")
    assert created and db.get_journal_trade(trade_id)["symbol"] == "M&M"

    db.init_db()                                  # every later start: no loss
    assert len(db.get_journal_trades()) == 1
    assert [s["symbol"] for s in db.get_stocks(1)] == ["INFY", "M&M"]


# ------------------------------------------------------------------- privacy
def test_journal_amounts_never_reach_the_log(caplog):
    caplog.set_level(logging.DEBUG)
    # Amounts that cannot appear by accident:
    #   487.65 x 137 x 1 = 66,808.05 paid; limit 9,753.02; charges 61.37
    secret = _trade(price_paid=487.65, lot_size=137, loss_limit=9753.02,
                    premium_shown=486.15, over_limit=1)
    trade_id, _ = db.add_journal_trade(secret, save_token="s")
    db.add_journal_trade(secret, save_token="s")
    db.update_journal_trade(trade_id, tj.exit_fields(
        exit_price=512.4, exit_date="2027-01-12", exit_reason="Target 1",
        charges=61.37))
    stored = db.get_journal_trades()
    tj.summarise(stored)
    tj.csv_text(stored)
    at = AppTest.from_function(_journal_app).run()
    assert not at.exception
    db.delete_journal_trade(trade_id)
    for mark in ("487.65", "66808", "66,808", "9753", "9,753", "512.4", "61.37",
                 "486.15"):
        assert mark not in caplog.text, mark


def test_nothing_that_leaves_the_machine_knows_about_the_journal():
    # Telegram, the monitor, the exports and the logger have no business
    # with the journal, so none of them may even name it.
    outward = [ROOT / "utils" / "export.py", ROOT / "alert_monitor.py",
               ROOT / "utils" / "logger.py", *sorted((ROOT / "alerts").glob("*.py"))]
    assert len(outward) > 5
    for path in outward:
        assert "journal" not in path.read_text(encoding="utf-8").lower(), path.name
    # The journal's own modules do not log at all.
    for path in (ROOT / "analysis" / "trade_journal.py",
                 ROOT / "ui" / "pages" / "trade_journal.py",
                 ROOT / "ui" / "components" / "journal_add.py"):
        source = path.read_text(encoding="utf-8")
        assert "get_logger" not in source and "import logging" not in source
    # Nor do the journal functions in the database module.
    database = (ROOT / "storage" / "database.py").read_text(encoding="utf-8")
    journal_part = database[database.index("# Trade journal"):database.index("# Helpers")]
    assert "def add_journal_trade" in journal_part and "logger" not in journal_part
    # The journal page fetches nothing: no data source, no network library.
    page = (ROOT / "ui" / "pages" / "trade_journal.py").read_text(encoding="utf-8")
    for name in ("from data", "import data", "yfinance", "requests", "nse_options"):
        assert name not in page, name


# ------------------------------------------- "Add to journal" (Trade Plan tab)
LOTS_CSV = (
    "UNDERLYING                          ,SYMBOL    ,JAN-27     ,FEB-27     \n"
    "Derivatives on Individual Securities,Symbol    ,JAN-27     ,FEB-27     \n"
    "INFOSYS LIMITED                     ,INFY      ,400        ,500        \n"
)


def _plan_tab() -> None:
    """The options section as the chart page draws it, for INFY."""
    import streamlit as st

    from analysis.trade_plan import attach_trade_plan
    from ui.components.option_sizing import render_option_sizing

    # ``far`` moves the zone, as a later scan might.
    proximal = 1200.0 if st.session_state.get("far") else 1300.0
    zone = {"category": "demand", "zone_type": "DBR", "proximal": proximal,
            "distal": proximal - 20.0, "odd_score": 7.0, "is_fresh": True,
            "is_tradeable": True, "zone_strength": "Strong",
            "entry_recommendation": "Entry Type 1 (aggressive)"}
    result = attach_trade_plan(
        {"current_price": 1310.0, "atr14": 20.0, "trend": "UP",
         "demand_zones": [zone], "supply_zones": []}, "Daily", "1y")
    render_option_sizing("INFY", result)


@pytest.fixture
def nse(monkeypatch):
    """Hand-made NSE answers: February 1300 and 1320 calls, 500 shares a lot.

    1300 CE asks 40.00; 1320 CE asks 30.00. Limit 10,00,000 x 2% = 20,000.
    """
    table = {"ok": True, "error": "", **lots_mod.parse_market_lots(LOTS_CSV)}
    strikes = {(FEB.isoformat(), strike, "CE"): {
        "ask": ask, "ltp": ask - 0.5, "iv": 25.0, "bid": ask - 1, "oi": 1, "volume": 1}
        for strike, ask in ((1300.0, 40.0), (1320.0, 30.0))}
    chain = {"ok": True, "error": "", "spot": 1310.0,
             "chain_timestamp": "20-Jan-2027 14:30:00", "expiries": [FEB],
             "covered_expiries": [FEB.isoformat()], "fetch_errors": [],
             "strikes": strikes}
    monkeypatch.setattr(sizing_ui, "load_lot_sizes",
                        lambda cache_only=False, today=None: table)
    monkeypatch.setattr(sizing_ui, "fetch_option_chain", lambda symbol: chain)
    monkeypatch.setattr(sizing_ui, "get_current_ist_time",
                        lambda: dt.datetime(2027, 1, 20, 14, 30))
    prefs_mod.save_preferences({"trading_money": 1000000.0,
                                "risk_per_trade_pct": 2.0})


def _labelled(elements, label: str):
    found = [e for e in elements if e.label.startswith(label)]
    assert len(found) == 1, (label, [e.label for e in elements])
    return found[0]


def _texts(at: AppTest) -> str:
    """Everything the page printed, as one string."""
    parts = [m.value for m in at.markdown] + [c.value for c in at.caption]
    for kind in (at.info, at.warning, at.success, at.error):
        parts += [e.value for e in kind]
    return " ".join(parts)


def _journal_section(at: AppTest):
    """The "Add to journal" expander on the Trade Plan tab.

    AppTest files an expander that has an icon under "status", not
    "expander", so both lists are searched.
    """
    [section] = [e for e in [*at.get("expander"), *at.get("status")]
                 if e.label == "Add to journal"]
    return section


def _loaded(at: AppTest | None = None) -> AppTest:
    at = at or AppTest.from_function(_plan_tab).run()
    return _labelled(at.button, "Load options").click().run()


def test_add_to_journal_is_prefilled_and_saves_what_was_typed(nse):
    at = AppTest.from_function(_plan_tab).run()
    assert not [b for b in at.button if b.label == "Save to journal"]   # no contract yet
    at = _loaded(at)
    assert not at.exception and db.get_journal_trades() == []
    assert _journal_section(at).proto.expanded is False      # folded until wanted

    # Prefilled: the premium shown (40.00), the suggested lot and today.
    #   40.00 x 500 = 20,000 a lot;  limit 20,000  ->  1 lot
    price = _labelled(at.number_input, "Price paid per share")
    lots = _labelled(at.number_input, "Lots bought")
    assert (price.value, lots.value) == (40.0, 1)
    assert _labelled(at.date_input, "Date bought").value == TODAY
    assert _labelled(at.toggle, "Practice trade").value is False
    assert "your limit of \u20b920,000" in _texts(at)

    # I paid 39.50, not 40.00, and typed a note.
    price.set_value(39.5)
    _labelled(at.text_input, "Note").set_value("limit order")
    at = _labelled(at.button, "Save to journal").click().run()
    assert not at.exception

    [saved] = db.get_journal_trades()
    assert (saved["price_paid"], saved["lots"], saved["entry_date"]) == (
        39.5, 1, "2027-01-20")
    assert (saved["is_practice"], saved["note"], saved["source"]) == (
        0, "limit order", "plan")
    # The copy of the plan and the size:
    assert (saved["symbol"], saved["option_type"], saved["strike"], saved["expiry"],
            saved["lot_size"]) == ("INFY", "CE", 1300.0, "2027-02-23", 500)
    assert (saved["stock_entry"], saved["stock_stop_loss"], saved["stock_target1"],
            saved["stock_target2"]) == (1302.0, 1278.0, 1350.0, 1374.0)
    assert (saved["plan_side"], saved["zone_type"], saved["odd_score"],
            saved["timeframe"]) == ("demand", "DBR", 7.0, "Daily")
    assert (saved["premium_shown"], saved["premium_source"], saved["suggested_lots"],
            saved["risk_pct"], saved["loss_limit"]) == (40.0, "Ask price", 1, 2.0, 20000.0)
    #   39.50 x 500 = 19,750, inside the 20,000 limit
    assert saved["over_limit"] == 0
    assert ("Saved to the journal: 1 lot of INFY 23 Feb 2027 1300 CE at "
            "\u20b939.50 a share, \u20b919,750 in all.") in _texts(at)
    assert not at.warning

    # The form is gone, so a second click has nothing to press.
    assert not [b for b in at.button if b.label == "Save to journal"]
    assert _journal_section(at).proto.expanded is True       # the result is in view
    at = _labelled(at.button, "Add another").click().run()
    assert _labelled(at.number_input, "Price paid per share").value == 40.0
    # The new form is drawn open, not folded away under the button pressed.
    assert _journal_section(at).proto.expanded is True
    assert len(db.get_journal_trades()) == 1


def test_a_cost_over_the_limit_is_warned_about_allowed_and_recorded(nse):
    at = _loaded()
    #   2 lots at 40.00:  40.00 x 500 x 2 = 40,000, twice the 20,000 limit
    _labelled(at.number_input, "Lots bought").set_value(2)
    _labelled(at.toggle, "Practice trade").set_value(True)
    at = _labelled(at.button, "Save to journal").click().run()
    [saved] = db.get_journal_trades()
    assert (saved["lots"], saved["over_limit"], saved["is_practice"]) == (2, 1, 1)
    assert saved["suggested_lots"] == 1 and saved["loss_limit"] == 20000.0
    assert [w.value for w in at.warning] == [
        "This cost \u20b940,000, more than your limit of \u20b920,000. It is saved "
        "and marked as over the limit."]
    assert "(practice trade)." in _texts(at)


def test_a_saved_trade_keeps_its_plan_numbers_after_settings_and_zones_change(nse):
    at = _labelled(_loaded().button, "Save to journal").click().run()
    [before] = db.get_journal_trades()
    assert (before["loss_limit"], before["stock_entry"]) == (20000.0, 1302.0)

    # The settings change (1,00,000 x 1% = 1,000) and a later scan moves the
    # zone to 1200 (entry 1202). The page shows the new plan ...
    prefs_mod.save_preferences({"trading_money": 100000.0, "risk_per_trade_pct": 1.0})
    at.session_state["far"] = True
    at = at.run()
    assert not at.exception and "\u20b91,000 (1% of your trading money)" in _texts(at)
    # ... and the journal entry still says what the plan said on the day.
    assert db.get_journal_trades() == [before]
    at = AppTest.from_function(_journal_app).run()
    assert not at.exception
    page = _texts(at)
    assert "1,302.00" in page and "1,350.00" in page and "1,202.00" not in page


def test_choosing_another_contract_starts_a_new_form(nse):
    at = _loaded()
    _labelled(at.number_input, "Price paid per share").set_value(12.34)
    at = _labelled(at.selectbox, "Strike").select(1320.0).run()
    # The 1320 call asks 30.00: the typed 12.34 belonged to the other strike.
    assert _labelled(at.number_input, "Price paid per share").value == 30.0
    at = _labelled(at.button, "Save to journal").click().run()
    [saved] = db.get_journal_trades()
    assert (saved["strike"], saved["price_paid"], saved["premium_shown"]) == (
        1320.0, 30.0, 30.0)


def _replayed_save() -> None:
    """One form's save callback fired three times, as a double click would."""
    import datetime as dt

    import streamlit as st

    from ui.components import journal_add

    prefill = {"source": "plan", "symbol": "INFY", "option_type": "CE",
               "strike": 1300.0, "expiry": "2027-02-23", "lot_size": 500,
               "loss_limit": 20000.0}
    st.session_state[journal_add._STATE] = {
        "contract": ("INFY", "c"), "token": "tok", "saved": None, "errors": []}
    st.session_state["jadd_price_tok"] = 40.0
    st.session_state["jadd_lots_tok"] = 1
    st.session_state["jadd_date_tok"] = dt.date(2027, 1, 20)
    journal_add._save("tok", prefill)
    journal_add._save("tok", prefill)              # the second click
    # Even with the page's own guard forgotten, the token stops a second row.
    st.session_state[journal_add._STATE]["saved"] = None
    journal_add._save("tok", prefill)
    # A click from a form that is no longer the open one (its token is not
    # the state's) saves nothing, even though its values are all there.
    st.session_state["jadd_price_old"] = 40.0
    st.session_state["jadd_lots_old"] = 1
    st.session_state["jadd_date_old"] = dt.date(2027, 1, 20)
    journal_add._save("old", prefill)


def test_a_double_click_on_save_makes_one_entry():
    at = AppTest.from_function(_replayed_save).run()
    assert not at.exception
    assert len(db.get_journal_trades()) == 1


# -------------------------------------------------------------- journal page
def _journal_app() -> None:
    from ui.pages.trade_journal import render_trade_journal_page

    render_trade_journal_page()


def _journal() -> AppTest:
    at = AppTest.from_function(_journal_app).run()
    assert not at.exception
    return at


def _flashes(at: AppTest) -> list[str]:
    return [e.value for kind in (at.success, at.error) for e in kind]


def test_an_empty_journal_draws_without_errors():
    at = _journal()
    page = _texts(at)
    assert "Showing REAL trades only." in page
    assert "No live prices are fetched on this page." in page
    assert "No open real trades." in page and "No closed real trades yet." in page
    assert any("Too few trades to judge yet: 0 closed real trades so far." in i.value
               for i in at.info)
    assert len(at.dataframe) == 0
    assert [t.label for t in at.tabs] == [
        "Open trades", "Closed trades", "Add a trade by hand", "Edit or delete"]


def test_open_trades_show_what_was_paid_and_the_days_left():
    db.add_journal_trade(_trade())                              # expires 23 Feb
    db.add_journal_trade(_trade(expiry="2027-01-25", lots=2, over_limit=1,
                                note="near expiry"))            # 5 days away
    at = _journal()
    page = _texts(at)
    assert "#1  M&amp;M 23 Feb 2027 3600 CE" in page
    assert "1 (200 shares a lot)" in page and "\u20b942.95 a share" in page
    #   42.95 x 200 x 1 = 8,590;   x 2 lots = 17,180
    assert "\u20b98,590" in page and "\u20b917,180" in page
    assert "34 (23 Feb 2027)" in page and "5 (25 Jan 2027)" in page
    assert "3,340.33" in page and "3,542.95" in page and "3,610.49" in page
    assert "RBR ODD 7 Daily" in page and "Note: near expiry" in page
    assert "Over the limit" in page
    # One caution: only the contract inside seven days.
    assert [w.value for w in at.warning] == [
        "Expires in 5 days. Stock options are physically settled: an "
        "in-the-money option held to expiry means taking or giving delivery "
        "of the whole lot."]


def test_closing_a_trade_shows_its_profit_after_charges():
    db.add_journal_trade(_trade())
    at = _journal()
    at.number_input(key="jclose_price_1").set_value(60.0)
    at.date_input(key="jclose_date_1").set_value(dt.date(2027, 1, 12))
    at.selectbox(key="jclose_reason_1").select("Target 1")
    at.number_input(key="jclose_charges_1").set_value(110.0)
    at = at.button(key="jclose_save_1").click().run()
    assert not at.exception

    closed = db.get_journal_trade(1)
    assert (closed["exit_price"], closed["exit_date"], closed["exit_reason"],
            closed["charges"]) == (60.0, "2027-01-12", "Target 1", 110.0)
    #   12,000 - 8,590 - 110 = +3,300;   3,300 / 8,590 = 38.4%
    assert _flashes(at) == [
        "Closed M&M 23 Feb 2027 3600 CE: +\u20b93,300 (+38.4% of the premium "
        "paid) after charges."]
    table = at.dataframe[-1].value
    assert list(table["Profit or loss"]) == ["+\u20b93,300"]
    assert list(table["% of premium"]) == ["+38.4%"]
    assert list(table["Total paid"]) == ["\u20b98,590"]
    assert list(table["Total received"]) == ["\u20b912,000"]
    assert list(table["Charges"]) == ["\u20b9110"]
    assert "No open real trades." in _texts(at)


def test_the_page_refuses_an_exit_before_the_entry_and_allows_a_worthless_expiry():
    db.add_journal_trade(_trade(entry_date="2027-01-04"))
    at = _journal()
    at.number_input(key="jclose_price_1").set_value(0.0)      # typed, not left
    at.date_input(key="jclose_date_1").set_value(dt.date(2027, 1, 3))
    at.selectbox(key="jclose_reason_1").select("Expired")
    at = at.button(key="jclose_save_1").click().run()
    assert _flashes(at) == [
        "M&M 23 Feb 2027 3600 CE was not closed. The exit date (03 Jan 2027) "
        "is before the entry date (04 Jan 2027)."]
    assert tj.is_open(db.get_journal_trade(1))

    # Price received typed as 0: expired worthless, the whole 8,590 is lost.
    at.date_input(key="jclose_date_1").set_value(dt.date(2027, 1, 19))
    at = at.button(key="jclose_save_1").click().run()
    closed = db.get_journal_trade(1)
    assert (closed["exit_price"], closed["exit_reason"], closed["charges"]) == (
        0.0, "Expired", 0.0)
    assert tj.profit(closed) == -8590.0
    assert _flashes(at) == [
        "Closed M&M 23 Feb 2027 3600 CE: \u2212\u20b98,590 (\u2212100.0% of the "
        "premium paid) after charges."]


def test_the_close_form_starts_empty_and_a_stray_click_closes_nothing():
    db.add_journal_trade(_trade())
    at = _journal()
    # Both start empty. The form used to open at 0 and "Target 1", so one
    # stray click saved a total loss marked as a target hit.
    assert at.number_input(key="jclose_price_1").value is None
    assert at.selectbox(key="jclose_reason_1").value is None
    close_form = lambda page: next(                           # noqa: E731
        e for e in page.expander if e.label == "Close this trade")
    assert close_form(at).proto.expanded is False

    at = at.button(key="jclose_save_1").click().run()
    assert not at.exception
    # The refused form stays open, ready for what is missing.
    assert close_form(at).proto.expanded is True
    assert _flashes(at) == [
        "M&M 23 Feb 2027 3600 CE was not closed. Type the price received per "
        "share (0 if the option expired worthless). Choose the reason the "
        "trade was closed."]
    assert tj.is_open(db.get_journal_trade(1))

    # A price with no reason is refused ...
    at.number_input(key="jclose_price_1").set_value(60.0)
    at = at.button(key="jclose_save_1").click().run()
    assert _flashes(at) == [
        "M&M 23 Feb 2027 3600 CE was not closed. Choose the reason the trade "
        "was closed."]
    assert tj.is_open(db.get_journal_trade(1))


def test_a_reason_without_a_price_is_refused_and_a_typed_zero_is_accepted():
    db.add_journal_trade(_trade())
    at = _journal()
    at.selectbox(key="jclose_reason_1").select("Expired")
    at = at.button(key="jclose_save_1").click().run()
    assert _flashes(at) == [
        "M&M 23 Feb 2027 3600 CE was not closed. Type the price received per "
        "share (0 if the option expired worthless)."]
    assert tj.is_open(db.get_journal_trade(1))

    # ... and 0, once typed, closes it:  0 - 8,590 = -8,590, all of it lost.
    at.number_input(key="jclose_price_1").set_value(0.0)
    at = at.button(key="jclose_save_1").click().run()
    closed = db.get_journal_trade(1)
    assert (closed["exit_price"], closed["exit_reason"]) == (0.0, "Expired")
    assert tj.profit(closed) == -8590.0


def test_the_page_keeps_practice_and_real_summaries_apart():
    for trade in _real_set():                                   # real: total -290
        db.add_journal_trade(trade)
    db.add_journal_trade(_closed(0.0, reason="Expired", is_practice=1))   # -8,590
    db.add_journal_trade(_trade(is_practice=1))

    at = _journal()
    page = _texts(at)
    assert "Summary of closed real trades" in page
    assert "2 practice trades not shown and not counted." in page
    assert ">4<" in page and ">50%<" in page                    # closed, win rate
    assert ">+\u20b92,150<" in page and ">\u2212\u20b94,590<" in page   # averages
    assert ">\u2212\u20b9290<" in page                           # total
    assert "\u20b98,590<" not in page.replace("\u2212\u20b94,590", "")  # no practice loss
    by_reason, by_plan, by_odd, closed = (d.value for d in at.dataframe)
    assert list(by_reason["Exit reason"]) == [
        "Target 1", "Stop loss", "Took profit early", "Other"]
    assert list(by_plan["Buy or sell plan"]) == ["Buy plan", "Sell plan", "No plan"]
    assert list(by_plan["Total"]) == ["\u2212\u20b91,290", "+\u20b91,000", "\u20b90"]
    assert list(by_odd["ODD score"]) == ["ODD 7", "ODD 6", "No score"]
    assert len(closed) == 4 and "No open real trades." in page
    assert any("Too few trades to judge yet: 4 closed real trades" in i.value
               for i in at.info)

    at = at.toggle(key="journal_show_practice").set_value(True).run()
    assert not at.exception
    page = _texts(at)
    assert "Showing PRACTICE trades only." in page
    assert "Summary of closed practice trades" in page
    assert "4 real trades not shown and not counted." in page
    assert ">0%<" in page and ">\u2212\u20b98,590<" in page       # win rate, total
    assert "\u20b9290<" not in page and "2,150" not in page       # nothing real
    assert len(at.dataframe[-1].value) == 1
    assert "#6  M&amp;M 23 Feb 2027 3600 CE" in page              # the open practice trade


def test_an_entry_is_edited_and_over_the_limit_follows_the_saved_limit():
    db.add_journal_trade(_trade())                 # 1 lot, 8,590, limit 10,000
    prefs_mod.save_preferences({"trading_money": 9900000.0})    # today's limit is huge
    at = _journal()
    assert "Copied from the plan when this was saved" in _texts(at)
    at.number_input(key="jedit_lots_1").set_value(2)
    at.text_input(key="jedit_note_1").set_value("added a lot")
    at = at.button(key="jedit_save_1").click().run()
    assert _flashes(at) == ["Entry #1 saved."]
    edited = db.get_journal_trade(1)
    #   42.95 x 200 x 2 = 17,180 against the 10,000 copied into the entry
    assert (edited["lots"], edited["note"], edited["over_limit"]) == (2, "added a lot", 1)
    assert edited["loss_limit"] == 10000.0 and edited["stock_entry"] == 3407.87

    # A bad edit changes nothing.
    at.number_input(key="jedit_price_1").set_value(0.0)
    at = at.button(key="jedit_save_1").click().run()
    assert _flashes(at) == [
        "Entry #1 was not changed. The price paid must be more than 0."]
    assert db.get_journal_trade(1)["price_paid"] == 42.95


def test_a_closed_entry_can_be_corrected_or_reopened():
    db.add_journal_trade(_closed(60.0, charges=110.0))
    at = _journal()
    at.number_input(key="jedit_exit_price_1").set_value(61.0)
    at = at.button(key="jedit_save_1").click().run()
    #   61.00 x 200 = 12,200;  12,200 - 8,590 - 110 = +3,500
    assert tj.profit(db.get_journal_trade(1)) == 3500.0
    # An exit dated before the entry is refused here too.
    at.date_input(key="jedit_exit_date_1").set_value(dt.date(2027, 1, 1))
    at = at.button(key="jedit_save_1").click().run()
    assert "is before the entry date" in _flashes(at)[0]
    assert db.get_journal_trade(1)["exit_date"] == "2027-01-12"

    at.date_input(key="jedit_exit_date_1").set_value(dt.date(2027, 1, 12))
    at.checkbox(key="jedit_reopen_1").check()
    at = at.button(key="jedit_save_1").click().run()
    reopened = db.get_journal_trade(1)
    assert tj.is_open(reopened) and reopened["exit_price"] is None


def test_delete_needs_a_confirm_step():
    db.add_journal_trade(_trade())
    db.add_journal_trade(_trade(symbol="INFY", strike=1300.0))
    at = _journal()
    assert at.selectbox(key="journal_edit_pick").value == 2      # newest first
    assert not [b for b in at.button if b.label == "Confirm delete"]

    at = at.button(key="jdel_ask_2").click().run()
    assert len(db.get_journal_trades()) == 2                     # asked, not deleted
    assert [w.value for w in at.warning] == [
        "Delete entry #2, INFY 23 Feb 2027 1300 CE, for good? This cannot be undone."]

    at = at.button(key="jdel_no_2").click().run()                # "Keep it"
    assert len(db.get_journal_trades()) == 2 and not at.warning

    at = at.button(key="jdel_ask_2").click().run()
    at = at.button(key="jdel_yes_2").click().run()               # "Confirm delete"
    assert not at.exception
    assert [t["id"] for t in db.get_journal_trades()] == [1]
    assert _flashes(at) == ["Deleted entry #2, INFY 23 Feb 2027 1300 CE."]
    assert at.selectbox(key="journal_edit_pick").value == 1


def test_a_confirm_for_one_entry_cannot_delete_another():
    def _stale_confirm() -> None:
        import streamlit as st

        from ui.pages import trade_journal

        st.session_state[trade_journal._DELETE_ASK] = 1
        trade_journal._confirm_delete(2)           # entry 2 was never asked about
        trade_journal._confirm_delete(1)           # and the question is now spent

    db.add_journal_trade(_trade())
    db.add_journal_trade(_trade())
    assert not AppTest.from_function(_stale_confirm).run().exception
    assert len(db.get_journal_trades()) == 2


def _manual_key(at: AppTest, name: str) -> str:
    token = at.session_state["journal_manual_state"]["token"]
    return f"jman_{name}_{token}"


def test_a_trade_is_added_by_hand_and_nothing_is_guessed():
    at = _journal()
    # Empty form: nothing is saved, and the lot size is not filled in.
    assert at.number_input(key=_manual_key(at, "lot_size")).value is None
    at = at.button(key=_manual_key(at, "save")).click().run()
    assert db.get_journal_trades() == []
    errors = [e.value for e in at.error]
    assert "The symbol is missing." in errors
    assert "The lot size must be at least 1." in errors
    assert "The price paid must be more than 0." in errors

    prefs_mod.save_preferences({"trading_money": 500000.0, "risk_per_trade_pct": 2.0})
    at.text_input(key=_manual_key(at, "symbol")).set_value("infy")
    at.selectbox(key=_manual_key(at, "option")).select("PE")
    at.number_input(key=_manual_key(at, "strike")).set_value(1280.0)
    at.date_input(key=_manual_key(at, "expiry")).set_value(FEB)
    at.number_input(key=_manual_key(at, "lot_size")).set_value(500)
    at.number_input(key=_manual_key(at, "price")).set_value(18.0)
    at.number_input(key=_manual_key(at, "stock_stop_loss")).set_value(1322.0)
    at.text_input(key=_manual_key(at, "note")).set_value("no plan")
    old_token = at.session_state["journal_manual_state"]["token"]
    at = at.button(key=_manual_key(at, "save")).click().run()
    assert not at.exception and not at.error

    [saved] = db.get_journal_trades()
    assert (saved["source"], saved["symbol"], saved["option_type"], saved["strike"],
            saved["expiry"], saved["lot_size"]) == (
        "manual", "INFY", "PE", 1280.0, "2027-02-23", 500)
    assert (saved["price_paid"], saved["lots"], saved["entry_date"],
            saved["note"]) == (18.0, 1, "2027-01-20", "no plan")
    assert (saved["plan_side"], saved["odd_score"], saved["stock_entry"],
            saved["stock_stop_loss"]) == ("", None, None, 1322.0)
    #   18.00 x 500 = 9,000 against today's limit of 5,00,000 x 2% = 10,000
    assert (saved["loss_limit"], saved["over_limit"]) == (10000.0, 0)
    assert _flashes(at) == ["Added INFY 23 Feb 2027 1280 PE: 1 lot at \u20b918.00, "
                            "\u20b99,000 in all."]
    # A new form with a new token: empty again, and the old save cannot replay.
    assert at.session_state["journal_manual_state"]["token"] != old_token
    assert at.number_input(key=_manual_key(at, "price")).value is None
    assert "#1  INFY 23 Feb 2027 1280 PE" in _texts(at)
