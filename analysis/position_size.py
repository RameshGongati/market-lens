"""Position size for ONE bought stock option (M31, options only).

Pure: no network, no Streamlit, no files, no logging. The caller hands in the
user's own two settings, the trade plan, one option contract's quote and
NSE's lot size for that contract's expiry month; this module answers "how
many lots fit inside the loss limit".

The rule, in full:

    limit        = trading money x risk %
    cost per lot = premium x lot size
    lots         = floor(limit / cost per lot)

The WHOLE premium counts as the loss. A bought option can go to zero, and a
stock gapping through the stop loss takes the option with it, so nothing
smaller than the premium is a safe figure to size on.

Separately, and FOR INFORMATION ONLY, the module estimates what the option
would lose if the stock went from the plan's entry to its stop loss
(Black-Scholes, see ``estimated_loss_at_stop``), and what it would gain or
lose if the stock reached Target 1 today or some days later (see
``estimated_result_at_target``), with the break-even at expiry beside it.
None of those figures ever changes the number of lots.

What this module will not do: estimate a missing input. No trading money, no
trade plan, no lot size or no usable price each return "no size" with the
reason. Zero lots, on the other hand, is a real answer and is returned as
one.

The trading money and the rupee limit are private to this machine. Nothing
here logs them, and the result is never attached to an analysis result (which
is what exports, the saved scan and Telegram alerts are built from).
"""

from __future__ import annotations

import datetime as dt
import math
from typing import Any

# ---- the user's settings ---------------------------------------------------
RISK_PCT_DEFAULT = 2.0       # % of trading money risked on one trade
RISK_PCT_MIN = 0.25
RISK_PCT_MAX = 10.0

# ---- contract defaults -----------------------------------------------------
# The suggested expiry is the nearest one at least this many days away, so a
# plan that needs days to reach its entry is not offered an expiring option.
MIN_DAYS_TO_EXPIRY = 10
# Stock options are physically settled: an in-the-money option held to expiry
# becomes a delivery obligation for the full lot. Caution inside this window.
PHYSICAL_SETTLEMENT_DAYS = 7

# ---- assumptions of the estimated loss (Black-Scholes) ---------------------
# None of these is a market quote. They are stated beside the estimate.
INTEREST_RATE = 0.065        # assumed annual risk-free rate, continuously compounded
DIVIDEND_YIELD = 0.0         # no dividend assumed before expiry
DAYS_PER_YEAR = 365          # calendar days; expiry is counted in calendar days

# ---- the estimated result at Target 1 --------------------------------------
# Days after today on which the stock is imagined to reach Target 1. An option
# loses time value while the stock travels, so a cheap, far strike can fit the
# loss limit and still lose money when the target is reached late.
TARGET_DAYS_LATER = (0, 10, 20)
TARGET_LOSS_WARNING = ("This option could lose money even if the stock "
                       "reaches Target 1.")

NOT_A_RECOMMENDATION = "Calculated from your own settings, not a recommendation."


# --------------------------------------------------------------- the settings
def clean_money(value: Any) -> float | None:
    """Trading money as a positive number, or None when it is not set.

    Blank, zero, negative and unreadable values all mean "not set": there is
    no default, and sizing never proceeds on an assumed amount.
    """
    try:
        money = float(value)
    except (TypeError, ValueError):
        return None
    return money if math.isfinite(money) and money > 0 else None


def clean_risk_pct(value: Any) -> float:
    """Risk per trade in percent, kept inside the allowed 0.25 to 10 range."""
    try:
        pct = float(value)
    except (TypeError, ValueError):
        return RISK_PCT_DEFAULT
    if not math.isfinite(pct):
        return RISK_PCT_DEFAULT
    return min(max(pct, RISK_PCT_MIN), RISK_PCT_MAX)


def _limit_paise(money: float, risk_pct: float) -> int:
    """The loss limit in whole paise, rounded DOWN.

    money x pct / 100 rupees = money x pct paise. Working in integer paise
    keeps "exactly fits" exact: 20.00 x 500 against a limit of 10,000 must be
    one lot, which binary floating point does not promise.
    """
    return math.floor(money * risk_pct + 1e-6)


def risk_limit(money: Any, risk_pct: Any) -> float | None:
    """The most that may be lost on one trade, in rupees; None without money."""
    cleaned = clean_money(money)
    if cleaned is None:
        return None
    return _limit_paise(cleaned, clean_risk_pct(risk_pct)) / 100


# ------------------------------------------------------- choosing a contract
def option_type_for(plan: dict[str, Any]) -> str:
    """A demand (long) plan buys a call, a supply (short) plan buys a put."""
    return "CE" if plan.get("category") == "demand" else "PE"


def days_to_expiry(expiry: dt.date, today: dt.date) -> int:
    """Calendar days from *today* to *expiry* (0 on expiry day)."""
    return (expiry - today).days


def default_expiry(expiries: list[dt.date], today: dt.date) -> dt.date | None:
    """The nearest expiry at least ``MIN_DAYS_TO_EXPIRY`` days away.

    When every listed expiry is nearer than that, the furthest one is the
    least bad default. No expiries at all gives None.
    """
    listed = sorted(e for e in expiries if days_to_expiry(e, today) >= 0)
    for expiry in listed:
        if days_to_expiry(expiry, today) >= MIN_DAYS_TO_EXPIRY:
            return expiry
    return listed[-1] if listed else None


def default_strike(strikes: list[float], price: float | None) -> float | None:
    """The strike nearest the stock price; the lower one on an exact tie."""
    if not strikes or not price or price <= 0:
        return None
    return min(sorted(strikes), key=lambda strike: abs(strike - price))


def contract_choices(chain: dict[str, Any] | None, option_type: str,
                     today: dt.date) -> dict[dt.date, list[float]]:
    """Every expiry the loaded chain quotes for *option_type*, with its strikes.

    *chain* is the dict ``data.nse_options.fetch_option_chain`` returns: its
    ``strikes`` are keyed ``(expiry ISO date, strike, "CE" | "PE")``. Expired
    dates are left out. An unusable chain gives an empty dict.
    """
    choices: dict[dt.date, list[float]] = {}
    if not chain or not chain.get("ok"):
        return choices
    for expiry_iso, strike, side in chain.get("strikes", {}):
        if side != option_type:
            continue
        expiry = dt.date.fromisoformat(expiry_iso)
        if days_to_expiry(expiry, today) >= 0:
            choices.setdefault(expiry, []).append(float(strike))
    return {expiry: sorted(choices[expiry]) for expiry in sorted(choices)}


def resolve_contract(choices: dict[dt.date, list[float]], price: float | None,
                     today: dt.date, expiry: dt.date | None = None,
                     strike: float | None = None,
                     ) -> tuple[dt.date | None, float | None]:
    """The expiry and strike to size: the user's picks, else the defaults.

    A pick that the chain does not carry (a strike listed for one expiry and
    not another, or a pick left over from before a reload) falls back to the
    default instead of pointing at a contract that is not there.
    """
    if expiry not in choices:
        expiry = default_expiry(list(choices), today)
    strikes = choices.get(expiry, []) if expiry else []
    if strike not in strikes:
        strike = default_strike(strikes, price)
    return expiry, strike


def pick_premium(record: dict[str, Any] | None) -> dict[str, Any]:
    """The price a buyer should size on, with where it came from.

    The ask is what a buyer pays, so it is used when there is one. Without
    an ask the last traded price stands in and is LABELLED as that, because
    it can be hours old. Neither gives ``price=None`` and the reason.
    """
    record = record or {}

    def _positive(key: str) -> float | None:
        try:
            value = float(record.get(key))
        except (TypeError, ValueError):
            return None
        return value if math.isfinite(value) and value > 0 else None

    ask = _positive("ask")
    if ask is not None:
        return {"price": ask, "source": "Ask price", "reason": ""}
    last = _positive("ltp")
    if last is not None:
        return {"price": last, "source": "Last traded price (no ask quoted)",
                "reason": ""}
    return {"price": None, "source": "",
            "reason": "This contract has no ask and no last traded price."}


# ------------------------------------------------------------- Black-Scholes
def _norm_cdf(x: float) -> float:
    """Standard normal cumulative distribution, from the error function."""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def black_scholes_price(option_type: str, spot: float, strike: float,
                        days: int, iv_pct: float,
                        rate: float = INTEREST_RATE,
                        dividend_yield: float = DIVIDEND_YIELD) -> float | None:
    """Black-Scholes value of a European call (``CE``) or put (``PE``).

        d1 = [ln(S/K) + (r - q + v^2/2) T] / (v sqrt(T)),   d2 = d1 - v sqrt(T)
        call = S e^(-qT) N(d1) - K e^(-rT) N(d2)
        put  = K e^(-rT) N(-d2) - S e^(-qT) N(-d1)

    *iv_pct* is the annual volatility in percent (28.5, not 0.285) and
    *days* is calendar days to expiry. On expiry day the value is the
    intrinsic value. Unusable inputs give None rather than a number.
    """
    if spot <= 0 or strike <= 0 or not iv_pct or iv_pct <= 0:
        return None
    call = option_type == "CE"
    if days <= 0:
        return max(spot - strike, 0.0) if call else max(strike - spot, 0.0)
    years = days / DAYS_PER_YEAR
    vol = iv_pct / 100.0
    spread = vol * math.sqrt(years)
    d1 = (math.log(spot / strike)
          + (rate - dividend_yield + vol * vol / 2.0) * years) / spread
    d2 = d1 - spread
    spot_pv = spot * math.exp(-dividend_yield * years)
    strike_pv = strike * math.exp(-rate * years)
    if call:
        return spot_pv * _norm_cdf(d1) - strike_pv * _norm_cdf(d2)
    return strike_pv * _norm_cdf(-d2) - spot_pv * _norm_cdf(-d1)


def _pricing_assumptions(iv_pct: float, days: int) -> str:
    """The Black-Scholes inputs, in words. One sentence for every estimate."""
    return (f"Black-Scholes with this strike's IV of {float(iv_pct):.1f}% "
            f"unchanged, {days} days to expiry as of today, an interest rate "
            f"of {INTEREST_RATE * 100:.1f}% and no dividend.")


def estimated_loss_at_stop(option_type: str, strike: float, iv_pct: float | None,
                           days: int, entry: float, stop_loss: float,
                           ) -> dict[str, Any]:
    """What one share's worth of the option loses from the entry to the stop loss.

    The option is priced twice with Black-Scholes: with the stock at the
    plan's ENTRY and with it at the plan's STOP LOSS. Both use the strike's
    own implied volatility, unchanged, and today's days to expiry, as if the
    whole move happened today. The difference is the estimate.

    It is an estimate, not a limit: time passing, volatility changing and a
    gap through the stop loss all move the real loss. Sizing never uses it.
    Without an implied volatility there is no estimate.
    """
    if not iv_pct or iv_pct <= 0:
        return {"available": False,
                "reason": "Not available: NSE shows no implied volatility "
                          "for this strike."}
    at_entry = black_scholes_price(option_type, entry, strike, days, iv_pct)
    at_stop = black_scholes_price(option_type, stop_loss, strike, days, iv_pct)
    if at_entry is None or at_stop is None:
        return {"available": False,
                "reason": "Not available: the option could not be priced."}
    return {
        "available": True, "reason": "",
        "value_at_entry": at_entry,
        "value_at_stop": at_stop,
        # A call loses as the stock falls to its stop loss, a put as it rises
        # to its stop loss, so entry minus stop is the loss for both.
        "loss_per_share": max(at_entry - at_stop, 0.0),
        "iv_pct": float(iv_pct),
        "days": days,
        "assumptions": _pricing_assumptions(iv_pct, days),
    }


def estimated_result_at_target(option_type: str, strike: float,
                               iv_pct: float | None, days: int, entry: float,
                               target1: float) -> dict[str, Any]:
    """What one share's worth of the option gains or loses at Target 1.

    BASELINE: the option's Black-Scholes value with the stock at the plan's
    ENTRY and today's days to expiry. It is the estimated value at the entry,
    NOT today's premium: the trade is taken when the stock reaches the entry,
    and that is the price being compared against.

    RESULT: the option's value with the stock at TARGET 1, minus the
    baseline, once for each of ``TARGET_DAYS_LATER`` (the target reached the
    same day, after 10 days, after 20 days). Each later case has that many
    fewer days to expiry and so less time value. A case that falls on or
    after the expiry day is skipped, not priced.

    Same strike IV, unchanged, and the same constants as the estimated loss.
    Information only: sizing never uses it. Without an implied volatility
    there is no estimate.
    """
    if not iv_pct or iv_pct <= 0:
        return {"available": False,
                "reason": "Not available: NSE shows no implied volatility "
                          "for this strike."}
    baseline = black_scholes_price(option_type, entry, strike, days, iv_pct)
    if baseline is None:
        return {"available": False,
                "reason": "Not available: the option could not be priced."}
    cases: list[dict[str, Any]] = []
    skipped: list[int] = []
    for later in TARGET_DAYS_LATER:
        days_left = days - later
        value = (black_scholes_price(option_type, target1, strike, days_left, iv_pct)
                 if days_left > 0 else None)
        if value is None:
            skipped.append(later)       # at or past expiry: nothing to price
            continue
        cases.append({
            "days_later": later, "days_left": days_left,
            "label": "same day" if later == 0 else f"after {later} days",
            "value_at_target": value,
            # Positive is a gain, negative a loss.
            "result_per_share": value - baseline,
        })
    if not cases:
        return {"available": False,
                "reason": "Not available: this option expires today."}
    return {
        "available": True, "reason": "",
        "value_at_entry": baseline,
        "cases": cases, "skipped": skipped,
        "iv_pct": float(iv_pct), "days": days,
        "assumptions": (
            f"Each figure is the option's estimated value with the stock at "
            f"Target 1 on that day, minus its estimated value with the stock "
            f"at the entry ({baseline:,.2f} a share), not today's premium. "
            + _pricing_assumptions(iv_pct, days)
            + (" Cases on or after the expiry day are left out."
               if skipped else "")),
    }


def breakeven_at_expiry(option_type: str, strike: float,
                        premium: float | None) -> float | None:
    """The stock price at expiry where the option is worth what was paid.

    A call held to expiry is worth stock - strike, so it pays back its
    premium at strike + premium. A put is worth strike - stock, so at
    strike - premium. No premium, no break-even.

    *premium* is whatever the option is taken to cost. ``size_position``
    passes the option's ESTIMATED VALUE AT THE ENTRY, because the plan buys
    when the stock reaches the entry and the premium then is not today's.
    """
    if premium is None or premium <= 0:
        return None
    return strike + premium if option_type == "CE" else strike - premium


def breakeven_beyond_target(option_type: str, breakeven: float | None,
                            target1: float) -> bool:
    """True when the stock must go PAST Target 1 to break even at expiry.

    Above the target for a call, below it for a put. Exactly at the target is
    not beyond it.
    """
    if breakeven is None:
        return False
    return breakeven > target1 if option_type == "CE" else breakeven < target1


# ----------------------------------------------------------------- the sizing
def _notes(days: int) -> list[str]:
    notes = [
        "Brokerage, taxes and other charges are not included.",
        "The premium is today's. Check it again when the stock reaches the entry.",
    ]
    if days <= PHYSICAL_SETTLEMENT_DAYS:
        notes.append(
            f"Expiry is {days} day{'' if days == 1 else 's'} away. Stock "
            "options are physically settled: an in-the-money option held to "
            "expiry means taking or giving delivery of the whole lot.")
    return notes


def size_position(*, symbol: str, money: Any, risk_pct: Any,
                  plan: dict[str, Any] | None, option_type: str, strike: float,
                  expiry: dt.date, record: dict[str, Any] | None,
                  lot_size: int | None, today: dt.date) -> dict[str, Any]:
    """Lots of one bought option that fit inside the loss limit.

    ``ok`` is True when a size was calculated, INCLUDING zero lots. When it
    is False, ``reason`` says which input is missing; whatever could still be
    worked out (premium, lot size, cost per lot) is filled in so the page can
    show it, but ``lots`` stays None.

    *record* is the contract's quote as ``data.nse_options`` normalises it
    (``ask``, ``ltp``, ``iv``). *lot_size* must be NSE's figure for this
    expiry's month, or None when it is unknown.
    """
    days = days_to_expiry(expiry, today)
    premium = pick_premium(record)
    limit = risk_limit(money, risk_pct)
    out: dict[str, Any] = {
        "ok": False, "reason": "",
        "contract": f"{symbol} {expiry.strftime('%d %b %Y')} {strike:g} {option_type}",
        "option_type": option_type, "strike": strike, "expiry": expiry,
        "days_to_expiry": days,
        "premium": premium["price"], "premium_source": premium["source"],
        "lot_size": lot_size, "cost_per_lot": None,
        "risk_pct": clean_risk_pct(risk_pct), "limit": limit,
        "lots": None, "total_cost": None, "headline": "",
        "estimate": {"available": False, "reason": "Not available without a trade plan."},
        # Result at Target 1 and break-even at expiry: information only.
        "target": {"available": False, "reason": "Not available without a trade plan."},
        "target1": None,
        # Break-even at expiry. "entry" = from the option's estimated value
        # with the stock at the plan's entry; "premium" = from today's
        # premium, the fallback when that value cannot be estimated.
        "breakeven": breakeven_at_expiry(option_type, strike, premium["price"]),
        "breakeven_basis": "premium", "breakeven_cost": premium["price"],
        "breakeven_beyond_target": False,
        "target_warning": False,
        "notes": _notes(days),
    }

    cost_paise = None
    if premium["price"] is not None and lot_size:
        # Premiums tick in paise, so the cost of a lot is a whole number of paise.
        cost_paise = round(premium["price"] * 100) * int(lot_size)
        out["cost_per_lot"] = cost_paise / 100

    has_plan = bool(plan and plan.get("ok"))
    if has_plan:
        out["estimate"] = estimated_loss_at_stop(
            option_type, strike, (record or {}).get("iv"), days,
            float(plan["entry"]), float(plan["stop_loss"]))
        if out["estimate"]["available"] and lot_size:
            out["estimate"]["loss_per_lot"] = (
                out["estimate"]["loss_per_share"] * int(lot_size))

        target1 = float(plan["target1"])
        out["target1"] = target1
        out["target"] = estimated_result_at_target(
            option_type, strike, (record or {}).get("iv"), days,
            float(plan["entry"]), target1)
        shown = out["target"].get("cases", [])
        if lot_size:
            for case in shown:
                case["result_per_lot"] = case["result_per_share"] * int(lot_size)

        # The plan buys when the stock reaches the ENTRY, and the premium then
        # is not today's ask: a stock that has to fall to a demand entry
        # makes the call cheaper on the way. So the break-even is worked out
        # from the option's estimated value at the entry (the same baseline
        # as the cases above). Without an IV there is no such estimate and
        # today's premium stays in place, flagged by ``breakeven_basis``.
        at_entry = black_scholes_price(
            option_type, float(plan["entry"]), strike, days,
            (record or {}).get("iv") or 0.0)
        if at_entry is not None and at_entry > 0:
            out["breakeven"] = breakeven_at_expiry(option_type, strike, at_entry)
            out["breakeven_basis"], out["breakeven_cost"] = "entry", at_entry
        out["breakeven_beyond_target"] = breakeven_beyond_target(
            option_type, out["breakeven"], target1)
        # Warn when reaching the target is not enough: a shown case is a
        # loss, or the break-even at expiry lies past the target.
        out["target_warning"] = (
            any(case["result_per_share"] < 0 for case in shown)
            or out["breakeven_beyond_target"])

    # Missing inputs, most basic first. None of them is ever estimated.
    if not has_plan:
        out["reason"] = "No trade plan, so there is nothing to size."
    elif limit is None:
        out["reason"] = ("Trading money is not set. Add it in Settings under "
                         "Position Sizing.")
    elif not lot_size:
        out["reason"] = ("NSE's market-lot file has no lot size for this "
                         "symbol in this expiry month.")
    elif premium["price"] is None:
        out["reason"] = premium["reason"]
    if out["reason"]:
        return out

    lots = _limit_paise(clean_money(money), out["risk_pct"]) // cost_paise
    out["ok"] = True
    out["lots"] = int(lots)
    out["total_cost"] = lots * cost_paise / 100
    if lots == 0:
        # A real answer: one lot of this contract is more than the limit.
        out["headline"] = "0 lots: too big for your limit"
    else:
        out["headline"] = f"{lots} lot{'' if lots == 1 else 's'}"
    if out["estimate"].get("available"):
        out["estimate"]["loss_total"] = out["estimate"]["loss_per_lot"] * lots
    for case in out["target"].get("cases", []):
        case["result_total"] = case["result_per_lot"] * lots
    return out
