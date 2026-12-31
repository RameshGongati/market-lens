"""Trade plan (M1 entry/stop loss/targets, M7 ATR buffer) and its surfaces.

Most tests use bars whose true range is the same every day, which makes the
Wilder ATR that exact number and the buffer 0.1 x it: every expected price
below can be checked by hand from the comment beside it.
"""
from __future__ import annotations

import copy
import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import pytest
from plotly.subplots import make_subplots

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import utils.export as export_mod  # noqa: E402
from alerts.telegram import format_zone_alert  # noqa: E402
from analysis.demand_supply import DemandSupplyAnalysis  # noqa: E402
import ui.pages.analysis_results as results_page  # noqa: E402
import data.market_heatmap as heatmap_data  # noqa: E402
import ui.pages.dashboard as dashboard  # noqa: E402
import ui.pages.market_heatmap as heatmap_page  # noqa: E402
import ui.pages.market_overview as overview  # noqa: E402
from analysis.trade_plan import (  # noqa: E402
    attach_trade_plan, build_trade_plan, latest_atr, plan_for_zone, plan_of,
    ROOM_NONE_NOTE, room_short, room_text, setup_row, setup_zone, timeframe_text,
)
from data.manager import plan_timeframe  # noqa: E402
from ui.components.stock_detail import (  # noqa: E402
    _add_trade_plan_lines, _header_badge, _setup_zone_rows,
)
from ui.pages.analysis_results import _plan_cells, _row_data  # noqa: E402


def _bars(n: int, true_range: float = 12.0) -> pd.DataFrame:
    """n identical bars around 500, so every true range is *true_range*."""
    half = true_range / 2
    return pd.DataFrame(
        {"Open": 500.0, "High": 500.0 + half, "Low": 500.0 - half,
         "Close": 500.0, "Volume": 1000},
        index=pd.bdate_range("2026-01-01", periods=n),
    )


def _zone(category: str, proximal: float, distal: float, **over) -> dict:
    zone = {
        "category": category, "zone_type": "DBR" if category == "demand" else "RBD",
        "proximal": proximal, "distal": distal, "odd_score": 7.0,
        "entry_recommendation": "Entry Type 1 (aggressive)",
        "zone_strength": "Strong", "is_fresh": True,
        "is_tradeable": True, "trade_warning": "",
    }
    return {**zone, **over}


def _result(price: float, demand=(), supply=(), **over) -> dict:
    result = {"current_price": price, "demand_zones": list(demand),
              "supply_zones": list(supply), "atr14": 12.0, "trend": "UP"}
    return {**result, **over}


def _plan(price: float, demand=(), supply=(), **over) -> dict:
    return build_trade_plan(_result(price, demand, supply, **over), "Daily", "1y")


# ------------------------------------------------------------------ ATR
def test_atr_of_constant_ranges_is_that_range():
    # Every true range is 12, so any average of them is 12.
    assert latest_atr(_bars(40)) == pytest.approx(12.0)


def test_atr_needs_fifteen_bars():
    # Bar 1 has no previous close, so 14 full true ranges need 15 bars.
    assert latest_atr(_bars(14)) is None
    assert latest_atr(_bars(15)) == pytest.approx(12.0)
    assert latest_atr(None) is None


def test_atr_of_a_flat_market_is_unusable():
    assert latest_atr(_bars(40, true_range=0.0)) is None


# ------------------------------------------------------- the arithmetic
def test_demand_plan_levels():
    # buffer    = 0.1 x 12           = 1.20
    # entry     = 500 + 1.20         = 501.20
    # stop loss = 490 - 1.20         = 488.80
    # risk      = 501.20 - 488.80    = 12.40
    # target 1  = 501.20 + 2 x 12.40 = 526.00
    # target 2  = 501.20 + 3 x 12.40 = 538.40
    plan = _plan(510.0, demand=[_zone("demand", 500.0, 490.0)])
    assert plan["ok"]
    assert plan["buffer"] == 1.2
    assert (plan["entry"], plan["stop_loss"], plan["risk"]) == (501.20, 488.80, 12.40)
    assert (plan["target1"], plan["target2"]) == (526.00, 538.40)
    assert plan["entry_type"] == "Entry Type 1 (aggressive)"
    assert timeframe_text(plan) == "Daily (1y of bars)"


def test_supply_plan_levels():
    # Mirror image: entry = 500 - 1.20 = 498.80, stop loss = 510 + 1.20 = 511.20
    # risk = 12.40, target 1 = 498.80 - 24.80 = 474.00, target 2 = 461.60
    plan = _plan(490.0, supply=[_zone("supply", 500.0, 510.0)])
    assert (plan["entry"], plan["stop_loss"], plan["risk"]) == (498.80, 511.20, 12.40)
    assert (plan["target1"], plan["target2"]) == (474.00, 461.60)


# --------------------------------------------------- room to the opposing zone
def _demand_with_supply_at(proximal: float) -> dict:
    return _plan(510.0, demand=[_zone("demand", 500.0, 490.0)],
                 supply=[_zone("supply", proximal, proximal + 8, is_tradeable=False)])


def test_opposing_zone_before_target1_is_flagged():
    # room = (518.56 - 501.20) / 12.40 = 1.40, short of the 2 that Target 1 needs
    plan = _demand_with_supply_at(518.56)
    assert plan["room_r"] == 1.40
    assert plan["target1_blocked"]


def test_opposing_zone_boundary_is_target1_itself():
    # Target 1 is 526.00. At it: not in the way. One paisa before it: blocked,
    # and room (24.79 / 12.40 = 1.9992) must not be rounded up to 2.00.
    at = _demand_with_supply_at(526.00)
    assert at["room_r"] == 2.00 and not at["target1_blocked"]
    before = _demand_with_supply_at(525.99)
    assert before["room_r"] == 1.99 and before["target1_blocked"]


def test_32_bit_price_noise_does_not_cross_a_boundary():
    # 32-bit prices land a hair off: 525.9999695 is 526.00 (not before Target
    # 1), and a price of 490.00 on a 490.0000305 distal is still at the line.
    assert not _demand_with_supply_at(525.9999695)["target1_blocked"]
    noisy = _zone("demand", 500.0000305, 490.0000305)
    plan = _plan(490.0, demand=[noisy])
    assert plan["ok"] and plan["entry"] == 501.20
    assert plan_for_zone(plan, noisy)["ok"]      # still recognised as its zone


def test_opposing_zone_for_a_supply_plan():
    # entry 498.80, target 1 474.00. Demand at 480: room = 18.80/12.40 = 1.51
    supply = [_zone("supply", 500.0, 510.0)]
    blocked = _plan(490.0, demand=[_zone("demand", 480.0, 470.0, is_tradeable=False)],
                    supply=supply)
    assert blocked["room_r"] == 1.51 and blocked["target1_blocked"]
    # Demand at 461.60: room = 37.20/12.40 = 3.00
    clear = _plan(490.0, demand=[_zone("demand", 461.6, 450.0, is_tradeable=False)],
                  supply=supply)
    assert clear["room_r"] == 3.00 and not clear["target1_blocked"]


def test_no_opposing_zone_is_not_flagged():
    plan = _plan(510.0, demand=[_zone("demand", 500.0, 490.0)])
    assert plan["room_r"] is None and plan["opposing_proximal"] is None
    assert not plan["target1_blocked"]
    # "No STRONG zone": the plan sees only displayed zones (score 5 or more,
    # tested at most once), so it cannot say the way is clear.
    assert room_text(plan) == "No strong zone ahead"
    assert room_short(plan) == "None strong"


def test_nearest_of_several_opposing_zones_counts():
    plan = _plan(510.0, demand=[_zone("demand", 500.0, 490.0)],
                 supply=[_zone("supply", 600.0, 610.0), _zone("supply", 550.0, 560.0)])
    assert plan["opposing_proximal"] == 550.0


def test_entry_already_inside_the_opposing_zone_has_no_room():
    # Supply 501-511 starts below the 501.20 entry: zero room, not "passed".
    plan = _plan(501.0, demand=[_zone("demand", 500.0, 490.0)],
                 supply=[_zone("supply", 501.0, 511.0, is_tradeable=False)])
    assert plan["room_r"] == 0.0 and plan["target1_blocked"]


# --------------------------------------------------------------- which zone
def test_nearest_tradeable_zone_wins_over_a_higher_score():
    plan = _plan(510.0, demand=[
        _zone("demand", 450.0, 440.0, odd_score=7.0),
        _zone("demand", 500.0, 490.0, odd_score=5.0)])
    assert plan["proximal"] == 500.0


def test_untradeable_zone_is_skipped_even_when_nearer():
    plan = _plan(510.0, demand=[_zone("demand", 500.0, 490.0)],
                 supply=[_zone("supply", 512.0, 520.0, is_tradeable=False)])
    assert plan["category"] == "demand"


# ------------------------------------------------- no plan, always with a reason
def test_score_boundary_at_five():
    below = _plan(510.0, demand=[_zone("demand", 500.0, 490.0, odd_score=4.5)])
    assert not below["ok"] and "below 5" in below["reason"]
    assert _plan(510.0, demand=[_zone("demand", 500.0, 490.0, odd_score=5.0)])["ok"]


@pytest.mark.parametrize("category, distal, holds, broken", [
    ("demand", 490.0, 490.0, 489.99),   # exactly at the distal holds (M46)
    ("supply", 510.0, 510.0, 510.01),
])
def test_price_beyond_the_distal_gives_no_plan(category, distal, holds, broken):
    zones = {category: [_zone(category, 500.0, distal)]}
    assert _plan(holds, **zones)["ok"]
    plan = _plan(broken, **zones)
    assert not plan["ok"] and "broken through" in plan["reason"]
    assert "entry" not in plan            # no price fields to misread


def test_price_inside_the_zone_keeps_the_plan_and_says_so():
    zone = [_zone("demand", 500.0, 490.0)]                # entry 501.20
    assert _plan(495.0, demand=zone)["entry_reached"]
    assert _plan(501.20, demand=zone)["entry_reached"]    # exactly at entry
    assert not _plan(501.21, demand=zone)["entry_reached"]


@pytest.mark.parametrize("atr", [None, 0.0, float("nan")])
def test_missing_atr_gives_no_plan(atr):
    plan = _plan(510.0, demand=[_zone("demand", 500.0, 490.0)], atr14=atr)
    assert not plan["ok"] and "ATR(14)" in plan["reason"]


def test_inverted_or_flat_zone_gives_no_plan():
    flat = _plan(510.0, demand=[_zone("demand", 500.0, 500.0)])
    assert not flat["ok"] and "no height" in flat["reason"]
    inverted = _plan(510.0, demand=[_zone("demand", 490.0, 500.0)])
    assert not inverted["ok"]


def test_target_below_zero_gives_no_plan():
    # entry 10 - 0.1 = 9.90, stop loss 14.10, risk 4.20, target 2 = -2.70
    plan = _plan(8.0, supply=[_zone("supply", 10.0, 14.0)], atr14=1.0)
    assert not plan["ok"] and "below zero" in plan["reason"]


def test_other_no_plan_reasons():
    warned = [_zone("demand", 500.0, 490.0, is_tradeable=False,
                    trade_warning="Sideways trend - avoid")]
    assert _plan(510.0, demand=warned)["reason"] == "Sideways trend - avoid"
    assert "No fresh zone" in _plan(510.0)["reason"]
    assert "price" in _plan(0.0, demand=[_zone("demand", 500.0, 490.0)])["reason"]
    assert _plan(510.0, error="Insufficient data")["reason"] == "Insufficient data"
    assert "Trend Following" in _plan(510.0, strategy="Trend Following")["reason"]
    # A scan saved before this feature has no plan at all.
    assert not plan_of({"current_price": 1.0})["ok"]


# --------------------------------------------------------------- end to end
def _dbr_frame() -> pd.DataFrame:
    """60 slowly rising boring candles, a sharp drop, a 2-candle base, then a
    2-candle rally: one demand zone in an uptrend."""
    rows = [(100 + .5 * i, 101.1 + .5 * i, 99.1 + .5 * i, 100.2 + .5 * i)
            for i in range(60)]
    rows += [
        (130.0, 130.4, 125.6, 126.0),   # leg-in: body 4.0 / range 4.8 = 83%
        (126.0, 126.6, 125.0, 126.2),   # base:   body 0.2 / range 1.6 = 13%
        (126.2, 126.8, 125.2, 126.0),   # base:   body 0.2 / range 1.6 = 13%
        (126.2, 133.0, 126.0, 132.6),   # leg-out: body 6.4 / range 7.0 = 91%
        (132.6, 138.4, 132.2, 138.0),   # leg-out: body 5.4 / range 6.2 = 87%
    ]
    rows += [(138 + .2 * i, 139 + .2 * i, 137 + .2 * i, 138.2 + .2 * i)
             for i in range(4)]
    df = pd.DataFrame(rows, columns=["Open", "High", "Low", "Close"],
                      index=pd.bdate_range("2026-01-01", periods=len(rows)))
    return df.assign(Volume=1000)


def test_plan_from_real_analysis_leaves_the_zones_untouched():
    df = _dbr_frame()
    result = DemandSupplyAnalysis().analyse("TEST", df)
    before = copy.deepcopy(result)
    attach_trade_plan(result, "Daily", "1y")
    plan = result.pop("trade_plan")

    assert result == before               # nothing but the new key was written
    zone = result["demand_zones"][0]
    assert (zone["proximal"], zone["distal"]) == (126.8, 125.0)
    # ATR 2.5448, buffer 0.2545. entry 127.05, stop loss 124.75, risk 2.30,
    # target 1 = 127.05 + 4.60 = 131.65, target 2 = 133.95
    assert result["atr14"] == pytest.approx(2.5448, abs=1e-4)
    assert (plan["entry"], plan["stop_loss"]) == (127.05, 124.75)
    assert (plan["target1"], plan["target2"]) == (131.65, 133.95)
    # Scan results are saved as JSON and read back in a new tab.
    assert json.loads(json.dumps(plan)) == plan


def test_timeframe_names_the_bars_actually_used():
    meta = {"requested_interval": "15m", "used_interval": "1d",
            "used_period": "1y", "fell_back": True, "message": ""}
    assert plan_timeframe(meta) == ("Daily", "1y")
    assert plan_timeframe(None) == ("", "")


# ------------------------------------------------------------------ Telegram
class _TelegramHTML(HTMLParser):
    """Fails on anything Telegram's HTML mode would reject."""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.open: list[str] = []

    def handle_starttag(self, tag, attrs):
        assert tag in {"b", "i", "u", "s", "a", "code", "pre"}, tag
        self.open.append(tag)

    def handle_endtag(self, tag):
        assert self.open.pop() == tag


def _assert_valid_html(message: str) -> None:
    parser = _TelegramHTML()
    parser.feed(message)
    parser.close()
    assert parser.open == []
    assert not re.search(r"&(?!(amp|lt|gt|quot);)", message)
    assert "<" not in re.sub(r"</?b>", "", message)


def test_telegram_message_carries_the_plan():
    zone = _zone("demand", 500.0, 490.0)
    plan = _plan(502.0, demand=[zone], supply=[_zone("supply", 518.56, 530.0)])
    msg = format_zone_alert("M&M", 502.0, zone, 0.4, trend="UP",
                            plan=plan_for_zone(plan, zone))
    for line in ("Entry: ₹501.20", "Stop loss: ₹488.80", "Target 1: ₹526.00",
                 "Risk to reward: 1:2 | Room: 1.40:1 to supply at 518.56",
                 "opposing zone is before Target 1", "Daily (1y of bars)"):
        assert line in msg
    assert "<b>M&amp;M</b>" in msg
    _assert_valid_html(msg)


def test_telegram_alert_never_carries_another_zones_plan():
    demand = _zone("demand", 500.0, 490.0)
    supply = _zone("supply", 512.0, 520.0, is_tradeable=False,
                   trade_warning="Supply zone in uptrend - risky per methodology")
    plan = _plan(510.0, demand=[demand], supply=[supply])
    assert plan["category"] == "demand"
    msg = format_zone_alert("TCS", 510.0, supply, 0.4, trend="UP",
                            plan=plan_for_zone(plan, supply))
    assert "No trade plan:</b> Supply zone in uptrend" in msg
    assert "Entry:" not in msg and "501.20" not in msg
    _assert_valid_html(msg)


# --------------------------------------------------------------------- chart
def _figure_with_plan(plan: dict, df: pd.DataFrame) -> go.Figure:
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True)
    fig.add_trace(go.Candlestick(x=df.index, open=df.Open, high=df.High,
                                 low=df.Low, close=df.Close), row=1, col=1)
    _add_trade_plan_lines(fig, df, plan)
    return fig


def test_chart_draws_four_labelled_lines_clear_of_each_other():
    df = _bars(40)
    plan = _plan(510.0, demand=[_zone("demand", 500.0, 499.0)], atr14=1.0)
    fig = _figure_with_plan(plan, df)
    assert [s.y0 for s in fig.layout.shapes] == [
        plan["entry"], plan["stop_loss"], plan["target1"], plan["target2"]]
    labels = [a.text for a in fig.layout.annotations]
    assert labels[0] == f"Entry {plan['entry']:,.2f}"
    assert labels[1].startswith("Stop loss ")
    assert labels[2].startswith("Target 1 (1:2) ")
    assert labels[3].startswith("Target 2 (1:3) ")
    # Zone labels sit at the last bar; these start at the first one.
    assert all(pd.Timestamp(a.x) == df.index[0] for a in fig.layout.annotations)
    # The lines are 1.20 apart at the closest; the labels are pushed apart.
    ys = sorted(a.y for a in fig.layout.annotations)
    span = max(506.0, plan["target2"]) - min(494.0, plan["stop_loss"])
    assert min(b - a for a, b in zip(ys, ys[1:])) >= span * 0.05 - 1e-9


def test_chart_draws_nothing_without_a_plan():
    assert not _figure_with_plan(_plan(510.0), _bars(40)).layout.shapes


# ------------------------------------------------------------- scan table
def test_table_rows_and_cells_show_the_plan():
    demand = _zone("demand", 500.0, 490.0, odd_score=5.0)
    supply = _zone("supply", 518.56, 530.0, odd_score=7.0, is_tradeable=False)
    with_plan = attach_trade_plan(_result(510.0, [demand], [supply]), "Daily", "1y")
    rows = {r["symbol"]: r for r in _row_data({"AAA": with_plan, "BBB": _result(10.0)})}

    # One zone per row: the supply zone scores higher (7.0), but the row's
    # Zone and ODD are the plan's demand zone, the one the Entry belongs to.
    assert (rows["AAA"]["zone"], rows["AAA"]["odd"]) == ("Demand", 5.0)
    entry, stop_loss, target1, room = _plan_cells(rows["AAA"]["plan"])
    assert "501.20" in entry and "Demand DBR" in entry
    assert "488.80" in stop_loss and "526.00" in target1
    assert "1.40:1" in room and "&#9888;" in room
    assert all("&mdash;" in c for c in _plan_cells(rows["BBB"]["plan"]))


# ------------------------------------------------------------------ exports
def test_exports_carry_the_plan(tmp_path, monkeypatch):
    import openpyxl
    monkeypatch.setattr(export_mod, "get_export_dir", lambda: tmp_path)
    demand = _zone("demand", 500.0, 490.0)
    results = {
        "AAA": attach_trade_plan(_result(510.0, [demand]), "Daily", "1y"),
        "OLD": _result(510.0, [demand]),          # saved before trade plans
    }
    sheet = openpyxl.load_workbook(
        export_mod.export_to_excel(results, "WL", "Demand/Supply Zones"))["Summary"]
    head, aaa, old = [list(r) for r in sheet.iter_rows(values_only=True)]
    at = head.index("Entry")
    assert head[at:at + 5] == ["Entry", "Stop Loss", "Target 1", "Target 2", "RR (Min)"]
    assert aaa[at:at + 5] == [501.20, 488.80, 526.00, 538.40, "None strong"]
    # The cell is short, so the note beside it says what was not counted.
    assert "No strong zone ahead" in aaa[-1] and "Weaker or repeatedly tested" in aaa[-1]
    assert old[-1].startswith("No Trade: ")
    assert export_mod.export_to_pdf(results, "WL", "Demand/Supply Zones").exists()
    assert "Entry 501.20 | Stop loss 488.80" in export_mod._pdf_plan_line(results["AAA"])


# ------------------------------------------------- one zone per row (setup_row)
# The case this section exists for. Trend UP, price 520.
#   Demand 500-480, score 5.5, agrees with the trend  -> the PLAN's zone.
#   Supply 560-580, score 7.0, against the trend      -> the HIGHEST score.
# Before, the row showed Supply / 7.0 / WAIT beside a demand entry of 501.20.
#   buffer = 0.1 x ATR 12 = 1.2   entry = 500 + 1.2 = 501.2
#   stop loss = 480 - 1.2 = 478.8  risk = 22.4      target 1 = 501.2 + 44.8 = 546.0
def _opposite_sides() -> dict:
    demand = _zone("demand", 500.0, 480.0, odd_score=5.5, zone_strength="Normal",
                   is_fresh=False)
    supply = _zone("supply", 560.0, 580.0, odd_score=7.0, zone_strength="Very Strong",
                   is_tradeable=False,
                   trade_warning="Supply zone in uptrend - risky per methodology")
    return attach_trade_plan(
        _result(520.0, [demand], [supply], symbol="AAA"), "Daily", "1y")


def _no_plan_result() -> dict:
    # Trend DOWN with only a demand zone: nothing agrees with the trend.
    demand = _zone("demand", 500.0, 480.0, odd_score=6.0, is_tradeable=False,
                   trade_warning="Demand zone in downtrend - risky per methodology")
    weaker = _zone("demand", 450.0, 440.0, odd_score=5.0, is_tradeable=False)
    return attach_trade_plan(
        _result(520.0, [weaker, demand], trend="DOWN", symbol="BBB"), "Daily", "1y")


def test_setup_zone_is_the_plans_zone_not_the_highest_score():
    result = _opposite_sides()
    assert result["trade_plan"]["ok"] and result["trade_plan"]["entry"] == 501.2
    assert setup_zone(result) is result["demand_zones"][0]

    row = setup_row(result)
    assert row["from_plan"] is True
    assert (row["side"], row["bias"], row["action"]) == ("Demand", "Bullish", "BUY")
    assert (row["odd"], row["strength"], row["freshness"]) == (5.5, "Normal", "Tested")
    assert row["tradeable"] is True


def test_setup_without_a_plan_keeps_the_highest_scoring_zone():
    result = _no_plan_result()
    assert result["trade_plan"]["ok"] is False
    # 6.0 beats 5.0, wherever it sits in the list.
    assert setup_zone(result) is result["demand_zones"][1]

    row = setup_row(result)
    assert row["from_plan"] is False
    assert (row["side"], row["odd"], row["bias"]) == ("Demand", 6.0, "Bullish")
    # Not tradeable, so no side is taken: WAIT, exactly as before plans.
    assert (row["tradeable"], row["action"]) == (False, "WAIT")


def test_setup_without_a_plan_still_says_buy_for_a_tradeable_zone():
    # A tradeable zone whose plan was refused for another reason (no ATR
    # here) is unchanged from before plans existed: BUY on its side.
    result = attach_trade_plan(
        _result(520.0, [_zone("demand", 500.0, 480.0)], atr14=None), "Daily", "1y")
    assert result["trade_plan"]["ok"] is False
    assert setup_row(result)["action"] == "BUY"


def test_setup_of_a_stock_without_zones_is_a_neutral_wait():
    for result in ({}, None, _result(520.0), {"error": "no data"}):
        row = setup_row(result)
        assert setup_zone(result) is None and row["zone"] is None
        assert (row["side"], row["bias"], row["action"]) == ("\u2014", "Neutral", "WAIT")
        assert (row["odd"], row["confirmation"], row["tradeable"]) == (0.0, "None", False)


def test_setup_supply_side_mirrors_demand():
    # Trend DOWN, price 520. Supply 540-560 (5.5) is the plan; demand 500-480
    # (7.0) is the higher score but against the trend.
    supply = _zone("supply", 540.0, 560.0, odd_score=5.5)
    demand = _zone("demand", 500.0, 480.0, odd_score=7.0, is_tradeable=False)
    result = attach_trade_plan(
        _result(520.0, [demand], [supply], trend="DOWN"), "Daily", "1y")
    row = setup_row(result)
    assert (row["side"], row["bias"], row["action"], row["odd"]) == (
        "Supply", "Bearish", "SELL", 5.5)


def test_confirmation_describes_the_plans_zone_only():
    result = _opposite_sides()
    plan_zone, other = result["demand_zones"][0], result["supply_zones"][0]

    # Another zone is confirmed: that says nothing about the plan's zone.
    result["confirmation_zones"] = [dict(other)]
    assert setup_row(result)["confirmation"] == "None"

    # The plan's own zone is confirmed. 5.5 >= 4.5, so "Strong".
    result["confirmation_zones"] = [dict(other), dict(plan_zone)]
    assert setup_row(result)["confirmation"] == "Strong"


def test_confirmation_without_a_plan_is_the_best_confirmed_zone():
    result = _no_plan_result()
    result["confirmation_zones"] = [_zone("supply", 600.0, 620.0, odd_score=3.5)]
    assert setup_row(result)["confirmation"] == "Moderate"      # 3.5 < 4.5
    result["confirmation_zones"].append(_zone("supply", 640.0, 660.0, odd_score=4.5))
    assert setup_row(result)["confirmation"] == "Strong"        # exactly 4.5


def test_setup_zone_survives_32_bit_prices_and_a_replaced_zone_list():
    result = _opposite_sides()
    # Yahoo's float32 noise on the zone lines must not lose the match.
    result["demand_zones"][0]["proximal"] = 499.99999
    assert setup_zone(result) is result["demand_zones"][0]

    # Zone list replaced after planning: still the plan's side, never the
    # other zone, and nothing is claimed about freshness or strength.
    result["demand_zones"] = []
    row = setup_row(result)
    assert (row["side"], row["action"], row["odd"]) == ("Demand", "BUY", 5.5)
    assert (row["freshness"], row["strength"]) == ("\u2014", "\u2014")


# ------------------------------------------ the same values on every surface
def test_results_row_shows_the_plans_zone_and_a_matching_action():
    rows = {r["symbol"]: r for r in _row_data(
        {"AAA": _opposite_sides(), "BBB": _no_plan_result(), "CCC": _result(100.0)})}

    a = rows["AAA"]
    assert (a["zone"], a["bias"], a["action"]) == ("Demand", "Bullish", "BUY")
    assert (a["odd"], a["strength"], a["freshness"]) == (5.5, "Normal", "Tested")
    assert a["plan"]["category"] == "demand" and a["tradeable"] is True

    b = rows["BBB"]                      # no plan: unchanged
    assert (b["zone"], b["odd"], b["action"], b["tradeable"]) == (
        "Demand", 6.0, "WAIT", False)
    c = rows["CCC"]                      # no zone: neutral wait row
    assert (c["zone"], c["bias"], c["odd"], c["action"]) == (
        "\u2014", "Neutral", 0.0, "WAIT")


def test_results_sort_and_filters_use_the_values_the_row_shows(monkeypatch):
    state: dict = {}
    monkeypatch.setattr(results_page.st, "session_state", state)
    results = {"AAA": _opposite_sides(), "BBB": _no_plan_result()}

    # Default sort is ODD high to low: BBB's 6.0 now leads AAA's 5.5. Under
    # the old rule AAA would have led on its supply zone's 7.0.
    assert [r["symbol"] for r in results_page._apply_view_filters(
        _row_data(results))] == ["BBB", "AAA"]

    # Status follows the row's side. AAA is Bullish (its plan), not Bearish.
    state["ar_status"] = "Bearish"
    assert results_page._apply_view_filters(_row_data(results)) == []
    state["ar_status"] = "Bullish"
    assert len(results_page._apply_view_filters(_row_data(results))) == 2

    # Strength offers the labels the column shows; AAA's plan zone is Normal.
    assert "Normal" in results_page._STRENGTH_OPTIONS
    state["ar_strength"] = "Normal"
    assert [r["symbol"] for r in results_page._apply_view_filters(
        _row_data(results))] == ["AAA"]
    state["ar_strength"] = "Very Strong"           # the supply zone's label
    assert results_page._apply_view_filters(_row_data(results)) == []


def test_screener_judges_a_planned_stock_by_the_zone_its_row_shows(monkeypatch):
    state: dict = {"screener_min_score": "6+"}
    monkeypatch.setattr(dashboard.st, "session_state", state)

    planned = _opposite_sides()
    planned["nearest_demand"] = planned["demand_zones"][0]
    planned["nearest_supply"] = planned["supply_zones"][0]
    # The row shows ODD 5.5, so "6+" must not pass on the supply zone's 7.0.
    assert dashboard._passes_screener(planned) is False
    state["screener_min_score"] = "5+"
    assert dashboard._passes_screener(planned) is True

    # No plan: judged by the nearest zones, as before.
    unplanned = _no_plan_result()
    unplanned["nearest_demand"] = unplanned["demand_zones"][1]     # score 6.0
    state["screener_min_score"] = "6+"
    assert dashboard._passes_screener(unplanned) is True


def test_chart_header_and_setup_rail_agree_with_the_plan():
    result = _opposite_sides()
    assert _header_badge(result) == ("BUY", "bullish")
    assert _setup_zone_rows(result) == [
        ("Zone", "Demand DBR (Tested)"), ("Zone Strength", "Normal"),
        ("ODD Score", "5.5 / 7")]

    # No plan, zone against the trend: WAIT in the warning tone, as before.
    assert _header_badge(_no_plan_result()) == ("WAIT", "warning")
    assert _setup_zone_rows(_no_plan_result())[2] == ("ODD Score", "6.0 / 7")
    # No zone at all: muted WAIT.
    assert _header_badge(_result(100.0)) == ("WAIT", "muted")
    assert _setup_zone_rows(_result(100.0)) == [("Zone", "No tradeable zone")]


def test_exports_carry_the_table_values(tmp_path, monkeypatch):
    import openpyxl

    monkeypatch.setattr(export_mod, "get_export_dir", lambda: tmp_path)
    results = {"AAA": _opposite_sides(), "BBB": _no_plan_result()}
    table = {r["symbol"]: r for r in _row_data(results)}

    # Excel: every zone column equals the results-table row, by header name.
    sheet = openpyxl.load_workbook(
        export_mod.export_to_excel(results, "WL", "Demand/Supply Zones"))["Summary"]
    header = [c.value for c in sheet[1]]
    for line in sheet.iter_rows(min_row=2, values_only=True):
        cells, row = dict(zip(header, line)), table[line[0]]
        assert cells["Action/Signal"] == row["action"]
        assert cells["Zone"] == row["zone"]
        assert cells["Zone Status"] == row["freshness"]
        assert cells["ODD"] == row["odd"]
        assert cells["Strength"] == row["strength"]
        assert cells["Confirmation"] == row["confirmation"]
    assert header.count("Strength") == 1         # one meaning per column name

    # PDF: the summary cells and the per-stock line are the same values.
    assert export_mod._setup_cells(results["AAA"]) == [
        "BUY", "Demand", "Tested", 5.5, "Normal", "None"]
    assert export_mod._pdf_setup_line(results["AAA"]) == (
        "Setup: Demand DBR | Tested | ODD 5.5 | Strength: Normal | "
        "Confirmation: None")
    assert export_mod._setup_cells(results["BBB"])[:2] == ["WAIT", "Demand"]
    assert export_mod.export_to_pdf(results, "WL", "Demand/Supply Zones").exists()


def test_trend_following_export_row_keeps_its_signal():
    tf = {"strategy": "Trend Following", "signal": "SELL", "strength": "Medium"}
    assert export_mod._setup_cells(tf) == [
        "SELL", "\u2014", "\u2014", "\u2014", "Medium", "\u2014"]


# ---------------------------------------- the same zone on the dashboard too
# AAA is the opposite-sides stock: plan on DEMAND (5.5), highest score SUPPLY
# (7.0, against the trend). Under the old highest-score rule it was listed as
# Best Short, counted Bearish and shown as a SELL that rendered as WAIT.
def _scan() -> dict:
    # SEL: trend DOWN, supply 540-560 scoring 6.0 is the plan -> SELL.
    sell = attach_trade_plan(
        _result(520.0, [], [_zone("supply", 540.0, 560.0, odd_score=6.0)],
                trend="DOWN"), "Daily", "1y")
    # BUY: trend UP, demand 500-490 scoring 7.0 is the plan -> BUY.
    buy = attach_trade_plan(
        _result(510.0, [_zone("demand", 500.0, 490.0)]), "Daily", "1y")
    return {"AAA": _opposite_sides(), "BBB": _no_plan_result(), "SEL": sell,
            "BUY": buy, "CCC": _result(100.0)}


def test_best_long_and_short_follow_the_plans_side():
    scan = _scan()
    # BUY stocks by ODD: BUY 7.0, then AAA 5.5. AAA is long, on its plan.
    assert overview._best_by_bias(scan, "bullish") == ["BUY", "AAA"]
    # Only SEL is a SELL. AAA's 7.0 supply zone no longer makes it a short.
    assert overview._best_by_bias(scan, "bearish") == ["SEL"]


def test_wait_stocks_are_never_best_long_or_best_short():
    # BBB has a demand zone scoring 6.0 but its Action is WAIT.
    scan = _scan()
    assert setup_row(scan["BBB"])["action"] == "WAIT"
    listed = overview._best_by_bias(scan, "bullish", limit=99) + \
        overview._best_by_bias(scan, "bearish", limit=99)
    assert "BBB" not in listed and "CCC" not in listed

    # A scan of WAIT stocks only: both lists are empty, not padded.
    waits = {"BBB": _no_plan_result(), "CCC": _result(100.0)}
    assert overview._best_by_bias(waits, "bullish") == []
    assert overview._best_by_bias(waits, "bearish") == []


def test_top_opportunities_lists_actions_first_then_wait():
    rows = overview._top_opportunities(_scan())
    # BUY/SELL by ODD (7.0, 6.0, 5.5), then WAIT (BBB 6.0). CCC has no zone.
    assert [(r["symbol"], r["action"]) for r in rows] == [
        ("BUY", "BUY"), ("SEL", "SELL"), ("AAA", "BUY"), ("BBB", "WAIT")]
    aaa = rows[2]
    assert (aaa["zone"], aaa["bias"], aaa["odd"], aaa["freshness"]) == (
        "Demand", "Bullish", 5.5, "Tested")

    # Every row equals the results table's row for that stock.
    table = {r["symbol"]: r for r in _row_data(_scan())}
    for row in rows:
        same = table[row["symbol"]]
        assert (row["zone"], row["odd"], row["action"], row["freshness"]) == (
            same["zone"], same["odd"], same["action"], same["freshness"])

    # Stocks equal on everything list by symbol, never by scan order.
    twins = {name: attach_trade_plan(
        _result(510.0, [_zone("demand", 500.0, 490.0)]), "Daily", "1y")
        for name in ("ZZZ", "MMM", "AAB")}
    assert [r["symbol"] for r in overview._top_opportunities(twins)] == [
        "AAB", "MMM", "ZZZ"]
    assert [r["symbol"] for r in overview._top_opportunities(_scan(), limit=2)] == [
        "BUY", "SEL"]


def test_scan_breadth_counts_the_plans_side():
    # Bullish: AAA (plan demand), BBB (demand, WAIT), BUY.  Bearish: SEL.
    # Tradeable = stocks whose Action is BUY or SELL: AAA, SEL, BUY.
    assert overview._scan_breadth(_scan()) == {
        "scanned": 5, "tradeable": 3, "bullish": 3, "bearish": 1}
    # The same counts as the results page's cards, which read the rows.
    rows = _row_data(_scan())
    assert sum(r["bias"] == "Bullish" for r in rows) == 3
    assert sum(r["bias"] == "Bearish" for r in rows) == 1


def test_heatmap_label_is_one_function_on_the_plans_side():
    scan = _scan()
    assert heatmap_data.setup_label(scan["AAA"]) == "Demand setup"
    assert heatmap_data.setup_label(scan["SEL"]) == "Supply setup"
    assert heatmap_data.setup_label(scan["BBB"]) == "Demand setup"   # fallback
    assert heatmap_data.setup_label(scan["CCC"]) == "No scan setup"
    assert heatmap_data.setup_label({}) == "No scan setup"
    assert heatmap_data.setup_label(None) == "No scan setup"
    assert heatmap_data.setup_label(
        {"confirmation_zones": [_zone("demand", 90.0, 85.0)]}) == "Confirmed zone"

    # A stock holding BOTH kinds of zone used to read "Demand setup" always.
    both = attach_trade_plan(
        _result(520.0, [_zone("demand", 500.0, 480.0, is_tradeable=False)],
                [_zone("supply", 540.0, 560.0)], trend="DOWN"), "Daily", "1y")
    assert heatmap_data.setup_label(both) == "Supply setup"

    # The page has no copy of its own, and its overlay uses the shared one.
    assert not hasattr(heatmap_page, "_setup_label")
    assert not hasattr(heatmap_data, "_setup_label")
    tiles = heatmap_page._overlay_stock_setups([{"symbol": "AAA"}, {"symbol": "SEL"}], scan)
    assert [t["setup"] for t in tiles] == ["Demand setup", "Supply setup"]
    # has_setup is unchanged: any displayed or confirmed zone counts.
    assert [t["has_setup"] for t in tiles] == [True, True]
    assert heatmap_data.setup_count(["AAA", "BBB", "CCC"], scan) == 2


def test_a_zone_without_a_side_is_placed_by_its_list():
    # Old fixtures and hand-made results carry bare zone dicts.
    assert setup_row({"supply_zones": [{"odd_score": 6.0}]})["side"] == "Supply"
    assert setup_row({"demand_zones": [{"odd_score": 6.0}]})["side"] == "Demand"


# ------------------------------------------------------------ "None strong"
def test_no_opposing_zone_is_worded_as_none_strong_everywhere():
    result = attach_trade_plan(
        _result(510.0, [_zone("demand", 500.0, 490.0)], symbol="AAA"), "Daily", "1y")
    plan = result["trade_plan"]
    assert plan["room_r"] is None

    room = _plan_cells(plan)[3]
    assert ">None strong<" in room and "Clear" not in room
    assert "No strong zone ahead" in room                       # tooltip
    assert "Weaker or repeatedly tested zones may still be ahead" in room

    assert export_mod._pdf_plan_cells(result)[3] == "None strong"
    line = export_mod._pdf_plan_line(result)
    assert "Room: No strong zone ahead." in line and ROOM_NONE_NOTE in line

    text = format_zone_alert("AAA", 510.0, result["demand_zones"][0], 1.0, "UP",
                             plan=plan)
    assert "Room: No strong zone ahead" in text
    assert "opposing zone ahead" not in text and "Clear" not in text


def test_room_wording_is_unchanged_when_a_zone_is_ahead():
    # Supply at 560: room = (560 - 501.2) / 22.4 = 2.625 -> 2.62 (rounded down).
    plan = _opposite_sides()["trade_plan"]
    assert room_short(plan) == "2.62:1"
    assert room_text(plan) == "2.62:1 to supply at 560.00"
    assert "Weaker" not in _plan_cells(plan)[3]


# ------------------------------------------------ export names (known issue 1)
def test_results_page_exports_under_the_right_watchlist_and_strategy(
        tmp_path, monkeypatch):
    import openpyxl
    import types

    shown: list[str] = []
    stub = types.SimpleNamespace(
        session_state={"trading_type": "Options Trading",
                       "enhancers": ["Fibonacci Confluence"]},
        success=shown.append, error=shown.append,
        download_button=lambda **kwargs: shown.append(kwargs["file_name"]),
    )
    monkeypatch.setattr(dashboard, "st", stub)
    monkeypatch.setattr(dashboard, "get_all_alerts", lambda: [])
    monkeypatch.setattr(export_mod, "get_export_dir", lambda: tmp_path)
    ctx = {"wl_name": "F&O Stocks", "analysis_type": "Demand/Supply Zones"}

    results_page._export_results("excel", {"AAA": _opposite_sides()}, ctx)
    results_page._export_results("pdf", {"AAA": _opposite_sides()}, ctx)
    assert not any("failed" in str(line) for line in shown), shown

    xlsx, = tmp_path.glob("*.xlsx")
    pdf, = tmp_path.glob("*.pdf")
    # The watchlist names the file. It used to be the strategy, whose "/"
    # pointed the path at a folder that does not exist.
    assert xlsx.name.startswith("market_lens_F&O Stocks_")
    assert pdf.name.startswith("market_lens_F&O Stocks_")
    sheet = openpyxl.load_workbook(xlsx)["Summary"]
    cells = dict(zip([c.value for c in sheet[1]], [c.value for c in sheet[2]]))
    assert cells["Primary Strategy"] == "Demand/Supply Zones"
    assert cells["Trading Type"] == "Options Trading"

    from pdf_reader import pdf_text
    text = pdf_text(pdf)
    assert "Watchlist: F&O Stocks" in text
    assert "Primary Strategy: Demand/Supply Zones" in text


# ------------------------------------------------- ranking inside a tie
# Most of a real scan ties at ODD 7.0, so what breaks the tie decides the
# dashboard. Every long below is a BUY scoring 7.0 on the SAME demand zone
# 500-490 with ATR 12:
#   buffer 1.2 -> entry 501.2, stop loss 488.8, risk 12.4
#   target 1 = 501.2 + 2 x 12.4 = 526.0
# Only the price and the zone in the way differ.
def _long(price: float, supply=(), **zone) -> dict:
    return attach_trade_plan(
        _result(price, [_zone("demand", 500.0, 490.0, **zone)], list(supply)),
        "Daily", "1y")


def _short(price: float) -> dict:
    # Trend DOWN, supply 540-560: entry 540 - 1.2 = 538.8.
    return attach_trade_plan(
        _result(price, [], [_zone("supply", 540.0, 560.0)], trend="DOWN"),
        "Daily", "1y")


def _tied_scan() -> dict:
    # A supply zone at 520 sits before target 1 (526): target 1 is blocked.
    in_the_way = [_zone("supply", 520.0, 530.0, is_tradeable=False)]
    return {
        # symbol: price                       distance from the 501.2 entry
        "ABLK": _long(502.0, in_the_way),   # 0.8 / 502 = 0.16%, but BLOCKED
        "ZFAR": _long(600.0),               # 98.8 / 600 = 16.47%
        "NEAS": _long(510.0),               # 8.8 / 510 = 1.73%  (twin of NEAR)
        "QHIT": _long(501.0),               # at or below 501.2: reached -> 0%
        "NEAR": _long(510.0),               # 8.8 / 510 = 1.73%
        # One notch lower on ODD: behind every 7.0 however close it is.
        "ALOW": _long(501.0, odd_score=6.5),
        "SFAR": _short(500.0),              # 38.8 / 500 = 7.76%
        "SNEA": _short(530.0),              # 8.8 / 530 = 1.66%
        "WAIT": _no_plan_result(),
    }


def test_entry_distance_is_a_percentage_of_price():
    scan = _tied_scan()
    rows = {r["symbol"]: r for r in overview._setup_rows(scan)}
    assert rows["QHIT"]["entry_distance_pct"] == 0.0
    assert scan["QHIT"]["trade_plan"]["entry_reached"] is True
    assert rows["NEAR"]["entry_distance_pct"] == pytest.approx(8.8 / 510 * 100)
    assert rows["ZFAR"]["entry_distance_pct"] == pytest.approx(98.8 / 600 * 100)
    assert rows["SNEA"]["entry_distance_pct"] == pytest.approx(8.8 / 530 * 100)
    assert rows["ABLK"]["target1_blocked"] is True
    assert rows["NEAR"]["target1_blocked"] is False
    # No plan: not blocked, and further than any stock that has a distance.
    assert rows["WAIT"]["target1_blocked"] is False
    assert rows["WAIT"]["entry_distance_pct"] == float("inf")
    assert overview._entry_distance_pct(scan["NEAR"]["trade_plan"], None) == float("inf")


def test_ties_rank_by_room_then_nearness_then_symbol():
    scan = _tied_scan()
    # 7.0s first: target 1 clear before blocked, then nearest the entry,
    # then symbol (NEAR before its twin NEAS). ABLK is alphabetically first
    # and nearest of all, and still last of the 7.0s. ALOW (6.5) follows.
    assert overview._best_by_bias(scan, "bullish", limit=99) == [
        "QHIT", "NEAR", "NEAS", "ZFAR", "ABLK", "ALOW"]
    assert overview._best_by_bias(scan, "bullish") == ["QHIT", "NEAR", "NEAS"]
    assert overview._best_by_bias(scan, "bearish") == ["SNEA", "SFAR"]

    # Top Opportunities mixes both sides by the same rule, then WAIT:
    #   0% QHIT, 1.66% SNEA, 1.73% NEAR, 1.73% NEAS, 7.76% SFAR, 16.47% ZFAR,
    #   blocked ABLK, then 6.5 ALOW, then WAIT.
    rows = overview._top_opportunities(scan)
    assert [r["symbol"] for r in rows] == [
        "QHIT", "SNEA", "NEAR", "NEAS", "SFAR", "ZFAR", "ABLK", "ALOW", "WAIT"]
    assert [r["action"] for r in rows][-1] == "WAIT"

    # The order does not depend on the order the scan produced them in.
    backwards = dict(reversed(list(scan.items())))
    assert [r["symbol"] for r in overview._top_opportunities(backwards)] == [
        r["symbol"] for r in rows]


def test_top_opportunities_shows_entry_and_room_from_the_plan(monkeypatch):
    import types

    drawn: list[str] = []
    monkeypatch.setattr(overview, "st", types.SimpleNamespace(
        markdown=lambda text, **kwargs: drawn.append(text)))
    scan = _tied_scan()
    overview._render_opportunity_table(overview._top_opportunities(scan))
    table = drawn[0]

    # The two columns are named as in the results table.
    assert ">Entry<" in table and ">RR (Min)<" in table
    assert "Entry Zone" not in table and ">R:R<" not in table

    cells = overview._opportunity_plan_cells
    # NEAR: entry 501.20, nothing strong ahead.
    entry, room = cells(scan["NEAR"]["trade_plan"])
    assert entry == "<b>501.20</b>"
    assert ">None strong<" in room and "No strong zone ahead" in room
    # ABLK: room = (520 - 501.2) / 12.4 = 1.516 -> 1.51 (the plan rounds
    # room DOWN, never up), flagged amber.
    entry, room = cells(scan["ABLK"]["trade_plan"])
    assert ">1.51:1<" in room and "#B4791A" in room
    assert "The opposing zone is before Target 1" in room
    # SNEA: the short's entry.
    assert cells(scan["SNEA"]["trade_plan"])[0] == "<b>538.80</b>"
    # WAIT: a dash in both, with the reason on hover.
    entry, room = cells(scan["WAIT"]["trade_plan"])
    assert entry == room and "&mdash;" in entry and "title='" in entry

    # And they are the results table's own values for the same stock.
    for symbol in ("NEAR", "ABLK", "SNEA"):
        plan = scan[symbol]["trade_plan"]
        ours = cells(plan)
        theirs = _plan_cells(plan)
        assert f"{plan['entry']:,.2f}" in ours[0] and f"{plan['entry']:,.2f}" in theirs[0]
        assert room_short(plan) in ours[1] and room_short(plan) in theirs[3]
    assert "501.20" in table and "538.80" in table and "1.51:1" in table
