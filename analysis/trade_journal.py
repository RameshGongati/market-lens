"""Trade journal for bought stock options: every calculation, in one place.

Pure: no database, no Streamlit, no network, no logging. ``storage/database``
keeps the rows and ``ui/pages/trade_journal`` draws them; this module turns a
plan and a size into a journal entry, checks what the user typed, and works
out profit, loss and the summary.

A journal entry is one dict (one row of the ``journal_trades`` table). It has
three parts:

- **the contract**: symbol, CE or PE, strike, expiry, lot size;
- **a COPY of the plan** as it stood when the trade was saved: the stock's
  entry, stop loss and targets, the zone's side, type and ODD score, the
  timeframe, the premium shown, the suggested lots and the loss limit. It is
  a copy on purpose. Zones are re-detected and settings change, and an old
  entry must keep saying what the plan said on the day;
- **what was actually done**: price paid per share, lots, date, and later the
  exit (price received, date, reason, total charges).

The arithmetic, in full:

    total paid     = price paid x lot size x lots
    total received = price received x lot size x lots
    profit or loss = total received - total paid - charges
    % of premium   = profit or loss / total paid x 100

Money is worked in whole paise so that sums of rupee amounts stay exact.

Practice trades and real trades are never added together: ``summarise`` takes
one kind or the other, never both.

The amounts in a journal entry are private to this machine. Nothing here logs
them. The only way out is the CSV the user downloads on purpose.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import math
from typing import Any

from analysis.position_size import PHYSICAL_SETTLEMENT_DAYS

# Why a trade was closed. The order is the order the page lists them in.
EXIT_REASONS = ("Target 1", "Target 2", "Stop loss", "Took profit early",
                "Cut early", "Expired", "Other")

# A win rate from a handful of trades says nothing. Below this many closed
# trades the summary carries the note instead of inviting a conclusion.
MIN_TRADES_TO_JUDGE = 20
TOO_FEW_TRADES = "Too few trades to judge yet"

# Open trades this close to expiry carry a caution: stock options are
# physically settled (same window as the position-size note).
EXPIRY_CAUTION_DAYS = PHYSICAL_SETTLEMENT_DAYS

# Labels for the plan a trade came from. A demand plan buys a call, a supply
# plan buys a put; a trade typed in by hand has no plan.
PLAN_LABELS = {"demand": "Buy plan", "supply": "Sell plan", "": "No plan"}

# The CSV, column by column. Tests pin this list.
CSV_COLUMNS = [
    "ID", "Practice", "Source", "Symbol", "Option", "Strike", "Expiry",
    "Lot size", "Bought on", "Price paid", "Lots", "Total paid",
    "Suggested lots", "Premium shown", "Premium source", "Loss limit",
    "Risk %", "Over limit", "Plan", "Zone type", "ODD score", "Timeframe",
    "Stock entry", "Stock stop loss", "Target 1", "Target 2", "Status",
    "Sold on", "Price received", "Total received", "Exit reason", "Charges",
    "Profit or loss", "Profit or loss %", "Note",
]


# -------------------------------------------------------------------- helpers
def _paise(amount: Any) -> int:
    """Rupees as whole paise. Premiums tick in paise, so this is exact."""
    return round(float(amount) * 100)


def as_date(value: Any) -> dt.date | None:
    """A date from a date, a datetime or an ISO string; None when unreadable."""
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _number(value: Any) -> float | None:
    """A finite number, or None for blank and unreadable values."""
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


# --------------------------------------------------------------- one trade
def contract_label(trade: dict[str, Any]) -> str:
    """ "M&M 25 Jan 2027 3600 CE" """
    expiry = as_date(trade.get("expiry"))
    when = expiry.strftime("%d %b %Y") if expiry else "?"
    return (f"{trade.get('symbol', '?')} {when} "
            f"{float(trade.get('strike') or 0):g} {trade.get('option_type', '')}")


def is_open(trade: dict[str, Any]) -> bool:
    """A trade is open until it has an exit date."""
    return not trade.get("exit_date")


def _shares(trade: dict[str, Any]) -> int:
    return int(trade["lot_size"]) * int(trade["lots"])


def total_paid(trade: dict[str, Any]) -> float:
    """Price paid per share x lot size x lots."""
    return _paise(trade["price_paid"]) * _shares(trade) / 100


def total_received(trade: dict[str, Any]) -> float | None:
    """Price received per share x lot size x lots; None while the trade is open."""
    if is_open(trade):
        return None
    return _paise(trade.get("exit_price") or 0) * _shares(trade) / 100


def profit(trade: dict[str, Any]) -> float | None:
    """Profit (positive) or loss (negative) in rupees AFTER charges.

    total received - total paid - charges. None while the trade is open:
    no live price is fetched, so an open trade has no result yet. An option
    that expired worthless has a price received of 0 and loses the whole
    premium plus charges.
    """
    if is_open(trade):
        return None
    shares = _shares(trade)
    paise = ((_paise(trade.get("exit_price") or 0) - _paise(trade["price_paid"]))
             * shares - _paise(trade.get("charges") or 0))
    return paise / 100


def profit_pct(trade: dict[str, Any]) -> float | None:
    """Profit or loss as a percentage of the premium paid."""
    result = profit(trade)
    paid = total_paid(trade)
    if result is None or paid <= 0:
        return None
    return result / paid * 100


def is_over_limit(price_paid: Any, lot_size: Any, lots: Any,
                  loss_limit: Any) -> bool:
    """True when what was actually paid is more than the loss limit.

    The whole premium counts as the loss, the same rule the size is worked
    out on. No limit recorded means there is nothing to be over.
    """
    limit = _number(loss_limit)
    if limit is None:
        return False
    return _paise(price_paid) * int(lot_size) * int(lots) > _paise(limit)


def days_to_expiry(trade: dict[str, Any], today: dt.date) -> int | None:
    """Calendar days from *today* to the contract's expiry (negative = past)."""
    expiry = as_date(trade.get("expiry"))
    return (expiry - today).days if expiry else None


def expiry_caution(trade: dict[str, Any], today: dt.date) -> str:
    """The caution for an OPEN trade near or past its expiry; "" otherwise."""
    days = days_to_expiry(trade, today)
    if days is None or not is_open(trade) or days > EXPIRY_CAUTION_DAYS:
        return ""
    if days < 0:
        return ("This contract has expired. Close the trade: reason "
                "\"Expired\", price received 0 if it expired worthless.")
    when = "today" if days == 0 else f"in {days} day{'' if days == 1 else 's'}"
    return (f"Expires {when}. Stock options are physically settled: an "
            "in-the-money option held to expiry means taking or giving "
            "delivery of the whole lot.")


# ----------------------------------------------------- building an entry
def prefill_from_plan(symbol: str, plan: dict[str, Any],
                      size: dict[str, Any]) -> dict[str, Any]:
    """Everything a journal entry copies from the plan and the size.

    *plan* is the trade plan (``analysis.trade_plan``) and *size* the result
    of ``analysis.position_size.size_position`` for the chosen contract. The
    values are COPIED here, so nothing that happens to the plan, the zones or
    the settings afterwards can change the entry.
    """
    return {
        "source": "plan",
        "symbol": symbol,
        "option_type": size["option_type"],
        "strike": float(size["strike"]),
        "expiry": as_date(size["expiry"]).isoformat(),
        "lot_size": int(size["lot_size"]),
        # the plan, as it stood
        "plan_side": plan.get("category") or "",
        "zone_type": plan.get("zone_type") or "",
        "odd_score": _number(plan.get("odd_score")),
        "timeframe": plan.get("timeframe") or "",
        "stock_entry": _number(plan.get("entry")),
        "stock_stop_loss": _number(plan.get("stop_loss")),
        "stock_target1": _number(plan.get("target1")),
        "stock_target2": _number(plan.get("target2")),
        # the size, as it stood
        "premium_shown": _number(size.get("premium")),
        "premium_source": size.get("premium_source") or "",
        "suggested_lots": size.get("lots") if size.get("ok") else None,
        "risk_pct": _number(size.get("risk_pct")),
        "loss_limit": _number(size.get("limit")),
    }


def new_trade(prefill: dict[str, Any], *, price_paid: float, lots: int,
              entry_date: dt.date, is_practice: bool = False,
              note: str = "") -> dict[str, Any]:
    """A complete, open journal entry: the copied plan plus what was done.

    ``over_limit`` is worked out here, against the loss limit in *prefill*
    (the limit at the time), and stored with the entry.
    """
    trade = {
        "source": "manual", "plan_side": "", "zone_type": "", "odd_score": None,
        "timeframe": "", "stock_entry": None, "stock_stop_loss": None,
        "stock_target1": None, "stock_target2": None, "premium_shown": None,
        "premium_source": "", "suggested_lots": None, "risk_pct": None,
        "loss_limit": None,
        **prefill,
        "price_paid": float(price_paid), "lots": int(lots),
        "entry_date": as_date(entry_date).isoformat(),
        "is_practice": 1 if is_practice else 0,
        "note": (note or "").strip(),
        "exit_date": None, "exit_price": None, "exit_reason": None,
        "charges": None,
    }
    trade["over_limit"] = 1 if is_over_limit(
        trade["price_paid"], trade["lot_size"], trade["lots"],
        trade["loss_limit"]) else 0
    return trade


# ------------------------------------------------------------------ checking
def entry_errors(trade: dict[str, Any]) -> list[str]:
    """What is wrong with an entry as typed; an empty list when it can be saved."""
    errors = []
    if not str(trade.get("symbol") or "").strip():
        errors.append("The symbol is missing.")
    if trade.get("option_type") not in ("CE", "PE"):
        errors.append("The option must be a call (CE) or a put (PE).")
    if (_number(trade.get("strike")) or 0) <= 0:
        errors.append("The strike must be more than 0.")
    if as_date(trade.get("expiry")) is None:
        errors.append("The expiry date is missing.")
    if int(_number(trade.get("lot_size")) or 0) < 1:
        errors.append("The lot size must be at least 1.")
    if (_number(trade.get("price_paid")) or 0) <= 0:
        errors.append("The price paid must be more than 0.")
    if int(_number(trade.get("lots")) or 0) < 1:
        errors.append("Lots bought must be at least 1.")
    if as_date(trade.get("entry_date")) is None:
        errors.append("The date bought is missing.")
    return errors


def exit_errors(trade: dict[str, Any], *, exit_price: Any, exit_date: Any,
                exit_reason: Any, charges: Any = None) -> list[str]:
    """What is wrong with an exit as typed; an empty list when it can be saved.

    A price received of 0 is allowed WHEN TYPED: that is an option that
    expired worthless. A price left empty is not 0, it is missing, and the
    reason has to be chosen too: the close form starts with both empty, so
    that pressing "Close trade" by mistake cannot record a total loss. An
    exit date before the entry date is refused.
    """
    errors = []
    price = _number(exit_price)
    if exit_price in (None, ""):
        errors.append("Type the price received per share (0 if the option "
                      "expired worthless).")
    elif price is None or price < 0:
        errors.append("The price received must be 0 or more.")
    sold = as_date(exit_date)
    bought = as_date(trade.get("entry_date"))
    if sold is None:
        errors.append("The exit date is missing.")
    elif bought is not None and sold < bought:
        errors.append(
            f"The exit date ({sold.strftime('%d %b %Y')}) is before the entry "
            f"date ({bought.strftime('%d %b %Y')}).")
    if exit_reason not in EXIT_REASONS:
        errors.append("Choose the reason the trade was closed.")
    fee = _number(charges)
    if charges not in (None, "") and (fee is None or fee < 0):
        errors.append("Total charges must be 0 or more.")
    return errors


def exit_fields(*, exit_price: Any, exit_date: Any, exit_reason: str,
                charges: Any = None) -> dict[str, Any]:
    """The four exit columns, ready to store. Blank charges are stored as 0."""
    return {
        "exit_price": float(exit_price),
        "exit_date": as_date(exit_date).isoformat(),
        "exit_reason": exit_reason,
        "charges": float(_number(charges) or 0.0),
    }


# ------------------------------------------------------------------- summary
def of_kind(trades: list[dict[str, Any]], practice: bool) -> list[dict[str, Any]]:
    """Only the practice trades, or only the real ones. Never both."""
    return [t for t in trades if bool(t.get("is_practice")) == bool(practice)]


def _group(label: str, results: list[float]) -> dict[str, Any]:
    wins = sum(1 for r in results if r > 0)
    return {
        "label": label, "trades": len(results), "wins": wins,
        "win_rate": wins / len(results) * 100 if results else None,
        "total": sum(_paise(r) for r in results) / 100,
        "average": (sum(_paise(r) for r in results) / 100 / len(results)
                    if results else None),
    }


def _odd_label(trade: dict[str, Any]) -> str:
    score = _number(trade.get("odd_score"))
    return f"ODD {score:g}" if score is not None else "No score"


def summarise(trades: list[dict[str, Any]], practice: bool = False) -> dict[str, Any]:
    """The summary of CLOSED trades of one kind (real, or practice).

    Open trades have no result and are only counted. A win is a profit above
    zero after charges; a trade that came out exactly level is neither a win
    nor a loss but still counts in the win rate's denominator.

        win rate     = wins / closed trades x 100
        average win  = sum of the profits / number of wins
        average loss = sum of the losses / number of losses   (a negative figure)

    With no closed trades every average is None and nothing divides by zero.
    """
    kind = of_kind(trades, practice)
    closed = [t for t in kind if not is_open(t)]
    results = [profit(t) for t in closed]
    wins = [r for r in results if r > 0]
    losses = [r for r in results if r < 0]

    def groups(key, order: list[str] | None = None) -> list[dict[str, Any]]:
        found: dict[str, list[float]] = {}
        for trade, result in zip(closed, results):
            found.setdefault(key(trade), []).append(result)
        labels = [label for label in (order or []) if label in found]
        labels += [label for label in found if label not in labels]
        return [_group(label, found[label]) for label in labels]

    by_odd = groups(_odd_label)
    # Highest score first; trades with no score (typed in by hand) last.
    by_odd.sort(key=lambda g: (g["label"] == "No score",
                               -float(g["label"][4:]) if g["label"] != "No score" else 0))
    return {
        "practice": bool(practice),
        "open": len(kind) - len(closed),
        "closed": len(closed),
        "wins": len(wins), "losses": len(losses),
        "flat": len(closed) - len(wins) - len(losses),
        "win_rate": len(wins) / len(closed) * 100 if closed else None,
        "average_win": sum(_paise(r) for r in wins) / 100 / len(wins) if wins else None,
        "average_loss": (sum(_paise(r) for r in losses) / 100 / len(losses)
                         if losses else None),
        "total": sum(_paise(r) for r in results) / 100,
        "enough": len(closed) >= MIN_TRADES_TO_JUDGE,
        "note": "" if len(closed) >= MIN_TRADES_TO_JUDGE else TOO_FEW_TRADES,
        "by_reason": groups(lambda t: t.get("exit_reason") or "Other",
                            list(EXIT_REASONS)),
        "by_plan": groups(lambda t: PLAN_LABELS.get(t.get("plan_side") or "",
                                                    "No plan"),
                          list(PLAN_LABELS.values())),
        "by_odd": by_odd,
    }


# ----------------------------------------------------------------------- CSV
def _cell(value: Any, decimals: int | None = None) -> str:
    if value is None or value == "":
        return ""
    if decimals is not None:
        return f"{float(value):.{decimals}f}"
    return str(value)


def csv_rows(trades: list[dict[str, Any]]) -> list[list[str]]:
    """One row per trade, in ``CSV_COLUMNS`` order, as plain text cells."""
    rows = []
    for t in trades:
        closed = not is_open(t)
        rows.append([
            _cell(t.get("id")),
            "Yes" if t.get("is_practice") else "No",
            "Plan" if t.get("source") == "plan" else "By hand",
            _cell(t.get("symbol")), _cell(t.get("option_type")),
            _cell(t.get("strike"), 2), _cell(t.get("expiry")),
            _cell(t.get("lot_size")), _cell(t.get("entry_date")),
            _cell(t.get("price_paid"), 2), _cell(t.get("lots")),
            _cell(total_paid(t), 2),
            _cell(t.get("suggested_lots")), _cell(t.get("premium_shown"), 2),
            _cell(t.get("premium_source")), _cell(t.get("loss_limit"), 2),
            _cell(t.get("risk_pct"), 2),
            "Yes" if t.get("over_limit") else "No",
            PLAN_LABELS.get(t.get("plan_side") or "", "No plan"),
            _cell(t.get("zone_type")), _cell(t.get("odd_score"), 1),
            _cell(t.get("timeframe")),
            _cell(t.get("stock_entry"), 2), _cell(t.get("stock_stop_loss"), 2),
            _cell(t.get("stock_target1"), 2), _cell(t.get("stock_target2"), 2),
            "Closed" if closed else "Open",
            _cell(t.get("exit_date")) if closed else "",
            _cell(t.get("exit_price"), 2) if closed else "",
            _cell(total_received(t), 2) if closed else "",
            _cell(t.get("exit_reason")) if closed else "",
            _cell(t.get("charges") or 0, 2) if closed else "",
            _cell(profit(t), 2) if closed else "",
            _cell(profit_pct(t), 2) if closed else "",
            _cell(t.get("note")),
        ])
    return rows


def csv_text(trades: list[dict[str, Any]]) -> str:
    """The journal as CSV text: a header row, then one row per trade."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    writer.writerows(csv_rows(trades))
    return buffer.getvalue()
