"""Trade plan for a demand/supply zone: entry, stop loss, targets (M1 + M7).

SINGLE SOURCE. The chart lines, the Trade Plan panel, the scan table, the
exports and the Telegram zone alert all read a plan built here, so they can
only disagree when they were computed from different bars. That is why every
plan names the timeframe and the history it came from.

The arithmetic, for a demand zone (a supply zone is the mirror image):
  buffer     = _BUFFER_ATR_MULTIPLIER x Wilder ATR(14)                   (M7)
  entry      = proximal + buffer      stop loss = distal - buffer        (M1)
  risk       = entry - stop loss
  target 1   = entry + 2 x risk       target 2  = entry + 3 x risk
  room       = (nearest opposing proximal - entry) / risk

Pure functions over an already-computed Demand/Supply result dict. Nothing
here writes to a zone, and nothing it produces can reach ``odd_score``.

Where a plan would mislead, the answer is "no plan" plus a reason, never an
estimate. Entry types stay text labels: the mechanics of M29 are not built.

ONE ZONE PER STOCK. ``setup_zone`` picks the zone a stock's summary describes
and ``setup_row`` turns it into the Zone / Zone Status / ODD / Strength /
Confirmation / Action values. The scan table, its filters and sorting, the
exports and the chart page's header and Setup rail all call them, so a row can
never show one zone's score beside another zone's entry price.
"""
from __future__ import annotations

import math
from typing import Any

import pandas as pd

from analysis.gap_signals import ATR_PERIOD, wilder_atr
from analysis.zone_engine.scoring import entry_recommendation

# M7: how far beyond the zone lines the entry and stop loss sit, in ATRs.
_BUFFER_ATR_MULTIPLIER = 0.1

# M1: "target at 2R minimum"; the second target is one more multiple of risk.
TARGET1_R = 2
TARGET2_R = 3

_NO_TRADE = "No Trade"   # scoring.entry_recommendation's label below score 5

# Wording for "nothing between the entry and the targets". The plan only sees
# DISPLAYED zones, so this is never a promise that the way is clear.
ROOM_NONE_SHORT = "None strong"
ROOM_NONE_NOTE = ("Only zones scoring 5 or more and tested at most once are "
                  "counted. Weaker or repeatedly tested zones may still be ahead.")

# A confirmed zone reads "Strong" from this score, "Moderate" below it. Confirmed
# zones sit on their own ladder (2.5 / 3.5 / 4.5 / 5.5), hence the half point.
_STRONG_CONFIRMATION_SCORE = 4.5


def latest_atr(bars: pd.DataFrame | None) -> float | None:
    """Wilder ATR(14) of the last bar, or None when it cannot be trusted.

    Needs ATR_PERIOD + 1 bars: the first bar has no previous close, so only
    from the 15th on are there 14 complete true ranges. The caller must pass
    COMPLETED bars, the same ones its zones were detected on.
    """
    if bars is None or len(bars) < ATR_PERIOD + 1:
        return None
    value = float(wilder_atr(bars).iloc[-1])
    return value if math.isfinite(value) and value > 0 else None


def no_plan(reason: str, timeframe: str = "", history: str = "") -> dict[str, Any]:
    """The "No Trade" answer: always carries its reason."""
    return {"ok": False, "reason": reason, "timeframe": timeframe,
            "history": history}


def attach_trade_plan(result: dict[str, Any], timeframe: str,
                      history: str = "") -> dict[str, Any]:
    """Build the plan and store it on *result* as ``trade_plan``.

    Call it AFTER the live price has been written to ``current_price``: the
    choice of zone and the broken-zone check both depend on that price.
    """
    result["trade_plan"] = build_trade_plan(result, timeframe, history)
    return result


def plan_of(result: dict[str, Any] | None) -> dict[str, Any]:
    """The plan stored on *result*; a reason when it predates trade plans."""
    plan = (result or {}).get("trade_plan")
    return plan if isinstance(plan, dict) else no_plan(
        "This result was saved before trade plans existed. Run the scan again.")


def build_trade_plan(result: dict[str, Any], timeframe: str,
                     history: str = "") -> dict[str, Any]:
    """Plan for the tradeable zone nearest to the current price.

    Args:
        result: Demand/Supply result: the displayed zones, ``current_price``
            and ``atr14`` (from the same bars as the zones).
        timeframe: Label of those bars, e.g. ``"Daily"``.
        history: How much history they cover, e.g. ``"1y"``.

    Returns:
        A JSON-safe dict. ``ok`` says whether there is a plan. If not,
        ``reason`` explains why and no price fields are present.
    """
    def refuse(reason: str) -> dict[str, Any]:
        return no_plan(reason, timeframe, history)

    if result.get("error"):
        return refuse(str(result["error"]))
    if result.get("strategy") == "Trend Following":
        return refuse("The Trend Following strategy does not use zones.")

    zones = [*(result.get("demand_zones") or []), *(result.get("supply_zones") or [])]
    if not zones:
        return refuse("No fresh zone scoring 5 or more.")
    tradeable = [z for z in zones if z.get("is_tradeable")]
    if not tradeable:
        warnings = sorted({z.get("trade_warning") for z in zones if z.get("trade_warning")})
        return refuse(warnings[0] if warnings else "No zone agrees with the trend.")

    # Yahoo serves 32-bit prices (336.0 arrives as 335.99999). Everything is
    # taken to the paisa first, so "exactly at the line" means what it says.
    price = round(_number(result.get("current_price")) or 0.0, 2)
    if price <= 0:
        return refuse("No valid current price.")

    zone = min(tradeable, key=lambda z: _nearness(z, price))
    score = float(zone.get("odd_score") or 0.0)
    if entry_recommendation(score) == _NO_TRADE:
        return refuse(f"Zone score {score:g} is below 5.")

    atr = _number(result.get("atr14"))
    if atr is None or atr <= 0:
        return refuse(f"Not enough price history for ATR({ATR_PERIOD}).")

    # +1 for demand (profit is upwards), -1 for supply. One formula for both
    # sides, so the two can never drift apart.
    demand = zone.get("category") == "demand"
    side = 1 if demand else -1
    proximal, distal = round(float(zone["proximal"]), 2), round(float(zone["distal"]), 2)

    # M46: any price strictly beyond the distal invalidates the zone, so this
    # refuses slightly earlier than the stop loss itself, which sits one
    # buffer further out. Exactly at the distal still holds.
    if side * (price - distal) < 0:
        return refuse(f"Price {price:,.2f} has broken through the zone "
                      f"(distal {distal:,.2f}).")

    # Rounded BEFORE deriving risk and targets, so the numbers on screen add
    # up when checked by hand.
    buffer = _BUFFER_ATR_MULTIPLIER * atr
    entry = round(proximal + side * buffer, 2)
    stop_loss = round(distal - side * buffer, 2)
    risk = round(side * (entry - stop_loss), 2)
    if side * (proximal - distal) <= 0 or risk <= 0:
        return refuse("The zone has no height, so there is no risk to measure.")
    target1 = round(entry + side * TARGET1_R * risk, 2)
    target2 = round(entry + side * TARGET2_R * risk, 2)
    if min(target1, target2) <= 0:
        return refuse("The zone is too tall for its price: a target falls below zero.")

    opposing = _nearest_opposing(zones, "supply" if demand else "demand", side, entry)
    room_r = None
    if opposing is not None:
        # Rounded DOWN: 1.998 must not read as "2.00:1" beside a warning that
        # Target 1 is blocked. An entry already inside the zone has no room.
        room = max(side * (opposing - entry), 0.0) / risk
        room_r = math.floor(room * 100 + 1e-6) / 100

    return {
        "ok": True, "reason": "", "timeframe": timeframe, "history": history,
        "category": zone["category"], "zone_type": str(zone.get("zone_type", "")),
        "proximal": proximal, "distal": distal, "odd_score": score,
        "entry_type": zone.get("entry_recommendation") or entry_recommendation(score),
        "atr": atr, "buffer": round(buffer, 4),
        "entry": entry, "stop_loss": stop_loss, "risk": risk,
        "target1": target1, "target2": target2,
        "opposing_proximal": opposing, "room_r": room_r,
        # Strictly before Target 1. A zone exactly at it is not in the way.
        "target1_blocked": opposing is not None and side * (opposing - target1) < 0,
        # Price is at or past the entry (inside the zone or its buffer). The
        # levels still hold, but this is no longer an order waiting for price.
        "entry_reached": side * (price - entry) <= 0,
    }


def plan_for_zone(plan: dict[str, Any], zone: dict[str, Any]) -> dict[str, Any]:
    """*plan* if it is about *zone*, otherwise "no plan" with the reason.

    An alert fires for the nearest zone on either side, tradeable or not, but
    a stock has one plan. Without this check a supply alert could carry the
    entry of the demand zone below it.
    """
    if not plan.get("ok"):
        return plan
    if _zone_key(zone) == _zone_key(plan):
        return plan
    reason = zone.get("trade_warning") or (
        f"The plan is for the {plan['category']} zone at {plan['proximal']:,.2f}, "
        "which is nearer.")
    return no_plan(reason, plan["timeframe"], plan["history"])


# ------------------------------------------------------------ one zone per stock
def setup_zone(result: dict[str, Any] | None) -> dict[str, Any] | None:
    """The ONE zone a stock's summary describes, or None without any zone.

    With a trade plan it is the plan's zone, so the score and Action shown
    beside an entry price belong to the zone that entry came from. Without a
    plan it is the highest-scoring displayed zone, as before plans existed.
    """
    result = result or {}
    zones = [*(result.get("demand_zones") or []), *(result.get("supply_zones") or [])]
    if not zones:
        return None
    plan = result.get("trade_plan")
    if isinstance(plan, dict) and plan.get("ok"):
        for zone in zones:
            if _zone_key(zone) == _zone_key(plan):
                return zone
        # The zone list was replaced after the plan was built. Describe the
        # plan's own zone from what the plan recorded, never a different zone.
        return {"category": plan["category"], "zone_type": plan["zone_type"],
                "proximal": plan["proximal"], "distal": plan["distal"],
                "odd_score": plan["odd_score"], "is_tradeable": True,
                "entry_recommendation": plan["entry_type"]}
    return max(zones, key=lambda z: z.get("odd_score", 0))


def setup_row(result: dict[str, Any] | None) -> dict[str, Any]:
    """Zone, Zone Status, ODD, Strength, Confirmation and Action for one stock.

    Every value describes ``setup_zone(result)``. Keys:
      zone          the zone dict itself, or None
      from_plan     True when that zone is the trade plan's zone
      side          "Demand" / "Supply" / "—"         (the Zone column)
      bias          "Bullish" / "Bearish" / "Neutral"  (the Status filter)
      freshness     "Fresh" / "Tested" / "—"          (Zone Status)
      odd           the zone's ODD score, 0.0 without a zone
      strength      the zone's strength label, "—" when unknown
      confirmation  "Strong" / "Moderate" / "None"
      tradeable     the zone agrees with the trend
      action        "BUY" / "SELL" on the zone's side when tradeable, else "WAIT"
    """
    result = result or {}
    zone = setup_zone(result)
    if zone is None:
        return {"zone": None, "from_plan": False, "side": "—",
                "bias": "Neutral", "freshness": "—", "odd": 0.0,
                "strength": "—", "confirmation": "None",
                "tradeable": False, "action": "WAIT"}

    plan = result.get("trade_plan")
    from_plan = isinstance(plan, dict) and bool(plan.get("ok"))
    # Every real zone names its side. A bare zone dict is placed by the list
    # it sits in, so a zone is never reported with no side at all.
    category = zone.get("category") or (
        "demand" if any(zone is z for z in result.get("demand_zones") or [])
        else "supply")
    demand = category == "demand"
    tradeable = bool(zone.get("is_tradeable"))

    # With a plan, "confirmed" is a statement about the plan's zone only.
    # Without one it is the stock's best confirmed zone, as before.
    confirmed = result.get("confirmation_zones") or []
    if from_plan:
        confirmed = [c for c in confirmed if _zone_key(c) == _zone_key(zone)]
    if confirmed:
        top = max(float(c.get("odd_score") or 0.0) for c in confirmed)
        confirmation = "Strong" if top >= _STRONG_CONFIRMATION_SCORE else "Moderate"
    else:
        confirmation = "None"

    if "is_fresh" in zone:
        freshness = "Fresh" if zone["is_fresh"] else "Tested"
    else:
        freshness = "—"
    return {
        "zone": zone, "from_plan": from_plan,
        "side": category.title(),
        "bias": "Bullish" if demand else "Bearish",
        "freshness": freshness,
        "odd": float(zone.get("odd_score") or 0.0),
        "strength": str(zone.get("zone_strength") or "—"),
        "confirmation": confirmation,
        "tradeable": tradeable,
        "action": ("BUY" if demand else "SELL") if tradeable else "WAIT",
    }


# --------------------------------------------------------------- shared wording
def timeframe_text(plan: dict[str, Any]) -> str:
    """``Daily (1y of bars)``. The history matters: the scan and the chart can
    both be Daily yet see different zones, because the chart loads more."""
    label = plan.get("timeframe") or "Unknown"
    return f"{label} ({plan['history']} of bars)" if plan.get("history") else label


def room_text(plan: dict[str, Any]) -> str:
    """Room to the opposing zone in words, e.g. ``3.40:1 to supply at 540.00``.

    Without one it says "no STRONG zone": only displayed zones are counted
    (see ``ROOM_NONE_NOTE``), so "no zone" or "clear" would overstate it.
    """
    if plan["room_r"] is None:
        return "No strong zone ahead"
    side = "supply" if plan["category"] == "demand" else "demand"
    return f"{plan['room_r']:.2f}:1 to {side} at {plan['opposing_proximal']:,.2f}"


def room_short(plan: dict[str, Any]) -> str:
    """Room for a narrow table cell: ``3.40:1`` or ``None strong``."""
    return ROOM_NONE_SHORT if plan["room_r"] is None else f"{plan['room_r']:.2f}:1"


# --------------------------------------------------------------------- helpers
def _number(value: Any) -> float | None:
    """*value* as a finite float, else None (NaN is truthy, so test it here)."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _zone_key(zone: dict[str, Any]) -> tuple[Any, float, float]:
    """Identity of a zone (or of a plan, which records the same three fields):
    its side and both lines, to the paisa."""
    return (zone.get("category"), round(float(zone["proximal"]), 2),
            round(float(zone["distal"]), 2))


def _nearness(zone: dict[str, Any], price: float) -> tuple[float, float, float]:
    """Sort key: distance to the zone (0 inside it), then to its proximal,
    then the higher score."""
    proximal, distal = float(zone["proximal"]), float(zone["distal"])
    to_proximal = abs(price - proximal)
    inside = min(proximal, distal) <= price <= max(proximal, distal)
    return (0.0 if inside else to_proximal, to_proximal,
            -float(zone.get("odd_score") or 0.0))


def _nearest_opposing(zones: list[dict[str, Any]], category: str, side: int,
                      entry: float) -> float | None:
    """Proximal of the first opposing zone price would meet after entry.

    Tested on the DISTAL, so a zone the entry already sits inside still
    counts: it is the most immediate obstacle, not one that has been passed.
    """
    ahead = [round(float(z["proximal"]), 2) for z in zones
             if z.get("category") == category
             and side * (float(z["distal"]) - entry) > 0]
    return min(ahead, key=lambda p: side * p) if ahead else None
