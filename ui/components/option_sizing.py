"""Options position size: the section under the plan on the Trade Plan tab.

Sizes ONE bought stock option against the user's own loss limit. All of the
arithmetic is in ``analysis/position_size.py`` (pure and tested); this module
only fetches, lets the user pick a contract and prints the result.

Three rules shape the code:

- **Nothing is fetched on page load.** The option chain and NSE's lot sizes
  are loaded by the "Load options" button and by nothing else. Before that
  the page reads the lot-size disk cache at most, which is a local file.
- **Picks live in a plain session value, not in the widgets.** Streamlit
  throws away the state of a widget that is not drawn during a run (Gotcha
  29), and this section is not drawn whenever the selected interval has no
  trade plan. The expiry and strike are kept in ``optsize_state`` and the two
  selectors only report into it through ``on_change`` callbacks. Nothing here
  calls ``st.rerun()``.
- **The loaded chain belongs to one stock.** ``optsize_state`` records the
  symbol it was loaded for and is dropped when another stock is opened.
- **The F&O ban is a warning, not a rule of the size.** A stock in NSE's
  ban list gets a red warning above the size; the calculation stays on
  screen and the lots are unchanged. The ban list is read from disk on page
  load and fetched only by the same "Load options" button. When it could
  not be checked a caption says so: silence must never read as "not in ban".

The trading money never leaves the screen: the size is returned to the chart
page for its "Position Size" row and is not written to the analysis result,
to a log, to an export or to a Telegram message. The one place a size is
kept is the trade journal, and only when the user presses "Save to journal"
(``ui/components/journal_add.py``): the entry copies the loss limit of the
day into the local database.
"""

from __future__ import annotations

from typing import Any

import streamlit as st

from analysis.position_size import (
    NOT_A_RECOMMENDATION,
    TARGET_LOSS_WARNING,
    clean_money,
    clean_risk_pct,
    contract_choices,
    option_type_for,
    resolve_contract,
    size_position,
)
from analysis.trade_plan import plan_of
from config.preferences import load_preferences
from data.nse_fno_ban import (
    IN_BAN,
    NOT_CHECKED,
    ban_info,
    ban_warning,
    current_ban_list,
    not_checked_caption,
    refresh_ban_list,
)
from data.nse_lot_sizes import (
    clean_symbol,
    has_listed_options,
    load_lot_sizes,
    lot_size_for,
    month_label,
)
from data.nse_options import fetch_option_chain, strike_record
from ui.components.journal_add import render_add_to_journal
from ui.components.panels import kv_row, section_title
from utils.helpers import format_inr
from utils.market_hours import get_current_ist_time

# Plain session value: {"symbol", "chain", "lots", "expiry", "strike",
# "ban_error"}. "ban_error" is only WHY the last Load options could not
# check the ban list ("" when it could); the list itself is never kept here.
_STATE = "optsize_state"
# Widget keys of the two selectors. They only report into _STATE.
_EXPIRY_PICK = "optsize_expiry_pick"
_STRIKE_PICK = "optsize_strike_pick"

_WARNING_COLOUR = "#B4791A"


def _money(amount: float | None) -> str:
    """Rupees in Indian grouping; paise shown only when there are any."""
    if amount is None:
        return "\u2014"
    return format_inr(amount, 0 if float(amount).is_integer() else 2)


def _signed_money(amount: float, decimals: int = 0) -> str:
    """Rupees with the sign in front: "+₹8,795" for a gain, "−₹1,512" for a loss."""
    value = round(amount, decimals)
    sign = "+" if value > 0 else "\u2212" if value < 0 else ""
    return sign + format_inr(abs(value), decimals)


def _state_for(symbol: str) -> dict[str, Any] | None:
    """The loaded options for *symbol*, dropping any loaded for another stock."""
    state = st.session_state.get(_STATE)
    if state and state.get("symbol") != symbol:
        _forget()
        return None
    return state


def _forget() -> None:
    """Drop the loaded chain and both selectors' own state."""
    for key in (_STATE, _EXPIRY_PICK, _STRIKE_PICK):
        st.session_state.pop(key, None)


def _load(symbol: str) -> None:
    """Fetch NSE's lot sizes and the live chain for *symbol*. Button only.

    The lot table comes first: when it says NSE lists no stock options on
    this symbol there is no chain to ask for.
    """
    _forget()
    # The ban list is fetched with the chain, and only when the cached one
    # should be replaced. It is not kept in optsize_state: the page reads it
    # from disk every time it draws, so it is never older than the cache.
    ban_view = refresh_ban_list()
    lots = load_lot_sizes()
    chain = None
    if has_listed_options(lots, symbol) is not False:
        chain = fetch_option_chain(symbol)
    st.session_state[_STATE] = {"symbol": symbol, "lots": lots, "chain": chain,
                                "expiry": None, "strike": None,
                                "ban_error": ban_view.get("reason", "")}


def _store_pick(field: str, widget_key: str) -> None:
    """Selector callback: copy the pick into the lasting ``optsize_state``.

    Choosing another expiry forgets the strike selector's own state, so the
    strike falls back to the default for the new expiry's list.
    """
    state = st.session_state.get(_STATE)
    if not state:
        return
    state[field] = st.session_state.get(widget_key)
    if field == "expiry":
        state["strike"] = None
        st.session_state.pop(_STRIKE_PICK, None)


def position_size_row(size: dict[str, Any] | None, full: bool) -> str:
    """Text of the "Position Size" row in the Trade Plan panels.

    The lots once a size is calculated; otherwise a pointer to where it is
    worked out (*full* is the Trade Plan tab itself, where that is just
    below the panel).
    """
    if size and size.get("ok"):
        if size["lots"] == 0:
            return size["headline"]
        return (f"{size['headline']} of {size['strike']:g} "
                f"{size['option_type']} ({size['expiry'].strftime('%d %b')})")
    return "Options: see below" if full else "Options: see the Trade Plan tab"


def _not_listed_text(symbol: str, lots: dict[str, Any]) -> str:
    if lots.get("kinds", {}).get(clean_symbol(symbol)) == "index":
        return (f"{symbol} is an index. Position sizing here covers stock "
                "options only.")
    return (f"{symbol} has no listed options: it is not in NSE's list of "
            "F&O stocks, so there is nothing to size.")


def _render_ban_notice(symbol: str) -> None:
    """The F&O ban warning, or the "not checked" caption, for *symbol*.

    Reads the ban list from disk (no network). Draws nothing for a stock
    that is not in ban, and nothing for a stock without listed options.
    """
    state = _state_for(symbol) or {}
    # The lot table this page is already using says whether the stock has
    # listed options: the one just loaded, else today's cached file.
    lots = state.get("lots") or load_lot_sizes(cache_only=True)
    info = ban_info(symbol, current_ban_list(), lots)
    if info is None:
        return
    if info["state"] == IN_BAN:
        st.error(ban_warning(info), icon=":material/block:")
    elif info["state"] == NOT_CHECKED:
        # After a Load options that could not read the list, say why it
        # failed rather than that it "has not been loaded yet".
        if state.get("ban_error"):
            st.caption(not_checked_caption({"reason": state["ban_error"]})
                       + " Press Load options to try again.")
        else:
            st.caption(not_checked_caption(info)
                       + " Press Load options to check it.")


def render_option_sizing(symbol: str, result: dict[str, Any]) -> dict[str, Any] | None:
    """Draw the options position-size section; return the size, if any.

    Returns the dict from ``size_position`` once a contract is chosen and
    None in every state before that (no plan, nothing loaded, no chain).
    """
    plan = plan_of(result)
    with st.container(border=True):
        section_title("Options Position Size", "bought options only")
        # A slot ABOVE the size for the ban warning. It is created here, at
        # the section's full width (Gotcha 30), and filled at the end of the
        # run, after "Load options" has had the chance to fetch the list.
        ban_slot = st.container()
        try:
            return _render_sizing_body(symbol, result, plan)
        finally:
            with ban_slot:
                _render_ban_notice(symbol)


def _render_sizing_body(symbol: str, result: dict[str, Any],
                        plan: dict[str, Any]) -> dict[str, Any] | None:
    """Everything under the section title. Returns the size, if any."""
    if not plan["ok"]:
        st.caption("No trade plan at this interval, so there is nothing to size.")
        return None

    option_type = option_type_for(plan)
    kind = "call" if option_type == "CE" else "put"
    side = "demand" if option_type == "CE" else "supply"

    # Local file only: today's cached lot table already says whether NSE
    # lists options on this stock, with no network on page load.
    cached = load_lot_sizes(cache_only=True)
    if has_listed_options(cached, symbol) is False:
        st.info(_not_listed_text(symbol, cached))
        return None

    state = _state_for(symbol)
    head, button = st.columns([3, 1])
    with button:
        # One fixed label: the same button loads and refreshes. A label
        # that changed with the state would read "Load" on the very run
        # that had just loaded.
        clicked = st.button(
            "Load options",
            icon=":material/download:", use_container_width=True,
            key="optsize_load",
            help="Fetches the live option chain and the lot sizes from "
                 "NSE. Takes up to 20 seconds.",
        )
    if clicked:
        with st.spinner("Loading the option chain from NSE\u2026"):
            _load(symbol)
        state = _state_for(symbol)
    with head:
        st.caption(
            f"A {side} plan is sized as a bought {kind} ({option_type}). "
            + ("Nothing is fetched from NSE until you press Load options."
               if not state else
               "Press Load options again to refresh the premium."))
    if not state:
        return None

    lots_table, chain = state["lots"], state["chain"]
    if has_listed_options(lots_table, symbol) is False:
        st.info(_not_listed_text(symbol, lots_table))
        return None
    if not chain or not chain.get("ok"):
        error = (chain or {}).get("error") or "no data returned"
        st.warning(f"The NSE option chain could not be loaded: {error}. "
                   "No size is calculated.")
        return None
    if not lots_table.get("ok"):
        st.warning("NSE's lot sizes could not be loaded: "
                   f"{lots_table.get('error') or 'no data returned'}. "
                   "Lot sizes are never guessed, so no size is calculated.")

    today = get_current_ist_time().date()
    choices = contract_choices(chain, option_type, today)
    price = float(result.get("current_price") or chain.get("spot") or 0.0)
    expiry, strike = resolve_contract(
        choices, price, today, state.get("expiry"), state.get("strike"))
    if expiry is None or strike is None:
        st.warning(f"NSE quotes no {option_type} contracts for {symbol} "
                   "right now. No size is calculated.")
        return None
    state["expiry"], state["strike"] = expiry, strike
    # A selector whose own state disagrees with the contract in force
    # (a pick the reloaded chain no longer carries) starts again from it.
    for widget_key, value in ((_EXPIRY_PICK, expiry), (_STRIKE_PICK, strike)):
        if st.session_state.get(widget_key, value) != value:
            st.session_state.pop(widget_key, None)

    expiries = list(choices)
    strikes = choices[expiry]
    pick_expiry, pick_strike = st.columns(2)
    with pick_expiry:
        st.selectbox(
            "Expiry", expiries, index=expiries.index(expiry),
            format_func=lambda e: (f"{e.strftime('%d %b %Y')} "
                                   f"({(e - today).days} days)"),
            key=_EXPIRY_PICK, on_change=_store_pick,
            args=("expiry", _EXPIRY_PICK),
            help="Default: the nearest expiry at least 10 days away.",
        )
    with pick_strike:
        st.selectbox(
            f"Strike ({option_type})", strikes, index=strikes.index(strike),
            format_func=lambda s: f"{s:,.2f}".rstrip("0").rstrip("."),
            key=_STRIKE_PICK, on_change=_store_pick,
            args=("strike", _STRIKE_PICK),
            help=f"Default: the strike nearest the stock price "
                 f"({price:,.2f}).",
        )

    prefs = load_preferences()
    size = size_position(
        symbol=symbol,
        money=clean_money(prefs.get("trading_money")),
        risk_pct=clean_risk_pct(prefs.get("risk_per_trade_pct")),
        plan=plan, option_type=option_type, strike=strike, expiry=expiry,
        record=strike_record(chain, expiry, strike, option_type),
        lot_size=lot_size_for(lots_table, symbol, expiry), today=today,
    )
    _render_size(size, chain)
    # Saving this contract to the trade journal: the plan and the size
    # are copied in, the user types what they actually paid.
    render_add_to_journal(symbol, plan, size, today)
    return size


def _render_size(size: dict[str, Any], chain: dict[str, Any]) -> None:
    """The result rows, the estimate and the standing notes."""
    kv_row("Contract", size["contract"])
    if size["premium"] is None:
        kv_row("Premium", "No price", tone=_WARNING_COLOUR)
    else:
        kv_row("Premium", f"{format_inr(size['premium'], 2)} \u00b7 "
                          f"{size['premium_source']}")
    month = month_label(size["expiry"])
    kv_row("Lot size",
           f"{size['lot_size']:,} ({month}, NSE market-lot file)"
           if size["lot_size"] else f"Unknown for {month}",
           tone="" if size["lot_size"] else _WARNING_COLOUR)
    kv_row("Cost per lot", _money(size["cost_per_lot"]))
    kv_row("Your limit",
           f"{_money(size['limit'])} ({size['risk_pct']:g}% of your trading money)"
           if size["limit"] is not None else "Not set",
           tone="" if size["limit"] is not None else _WARNING_COLOUR)

    if not size["ok"]:
        kv_row("Lots", "No size", tone=_WARNING_COLOUR)
        st.info(size["reason"])
    else:
        kv_row("Lots", size["headline"],
               tone=_WARNING_COLOUR if size["lots"] == 0 else "#16794A")
        kv_row("Total cost", _money(size["total_cost"]))
        if size["lots"] == 0:
            st.warning(
                f"0 lots: too big for your limit. One lot costs "
                f"{_money(size['cost_per_lot'])} and your limit is "
                f"{_money(size['limit'])}.")

    estimate = size["estimate"]
    label = "Est. loss at the stop loss"
    if not estimate.get("available"):
        kv_row(label, estimate["reason"])
    else:
        per_lot = estimate.get("loss_per_lot")
        if per_lot is None:
            text = f"{format_inr(estimate['loss_per_share'], 2)} per share"
        else:
            text = f"{_money(round(per_lot))} per lot"
            if size["ok"] and size["lots"] > 1:
                text += (f" \u00b7 {_money(round(estimate['loss_total']))} "
                         f"for {size['lots']} lots")
        kv_row(label, text)
        st.caption(
            "For information only, never used for the size above: what the "
            "option would lose if the stock went from the plan's entry to "
            "its stop loss. " + estimate["assumptions"])

    _render_target(size)

    for note in size["notes"]:
        st.caption(note)
    stamp = chain.get("chain_timestamp") or chain.get("fetched_at") or ""
    if stamp:
        st.caption(f"Option chain as of {stamp}.")
    st.caption(f"**{NOT_A_RECOMMENDATION}**")


def _render_target(size: dict[str, Any]) -> None:
    """Estimated result at Target 1, the break-even at expiry and the warning.

    One row per case (target reached the same day, after 10 days, after 20
    days), per lot, a loss in the warning colour. Information only: nothing
    here changes the lots above.
    """
    target = size["target"]
    label = "Est. result at Target 1"
    if not target.get("available"):
        kv_row(label, target["reason"])
    else:
        many = size["ok"] and size["lots"] > 1
        for case in target["cases"]:
            per_lot = case.get("result_per_lot")
            if per_lot is None:
                # No lot size for this month: the per-share figure is all
                # there is, and it is still worth showing.
                amount = round(case["result_per_share"], 2)
                text = f"{_signed_money(amount, 2)} per share"
            else:
                amount = round(per_lot)
                text = f"{_signed_money(amount)} per lot"
                if many:
                    text += (f" \u00b7 {_signed_money(case['result_total'])} "
                             f"for {size['lots']} lots")
            kv_row(f"{label}, {case['label']}", text,
                   tone=_WARNING_COLOUR if amount < 0 else "")

    breakeven = size.get("breakeven")
    call = size["option_type"] == "CE"
    # The plan buys at the entry, so the break-even is worked out from the
    # option's estimated value there. Today's premium is only the fallback
    # when there is no IV to estimate that value from, and the label says so.
    from_entry = size.get("breakeven_basis") == "entry"
    if breakeven is not None:
        beyond = size.get("breakeven_beyond_target")
        sign = "+" if call else "\u2212"
        cost = "est. value at the entry" if from_entry else "today's premium"
        text = (f"{breakeven:,.2f} (strike {size['strike']:,.2f} {sign} "
                f"{cost} {size['breakeven_cost']:,.2f})")
        if beyond:
            text += f" \u00b7 beyond Target 1 of {size['target1']:,.2f}"
        kv_row("Break-even at expiry (bought at the entry)" if from_entry
               else "Break-even at expiry (at today's premium)", text,
               tone=_WARNING_COLOUR if beyond else "")
    if size.get("target_warning"):
        st.warning(TARGET_LOSS_WARNING)

    parts = []
    if target.get("available"):
        parts.append(
            "For information only, never used for the size above: what the "
            "option would gain or lose if the stock reached Target 1 "
            f"({size['target1']:,.2f}) on the same day or later. "
            + target["assumptions"])
    if breakeven is not None and from_entry:
        parts.append(
            "Break-even at expiry is the strike "
            f"{'plus' if call else 'minus'} the option's estimated value at "
            "the entry: where the stock has to be on expiry day for an "
            "option bought at the entry to be worth what was paid. Today's "
            "premium is not used, because the plan buys when the stock "
            "reaches the entry.")
    elif breakeven is not None:
        parts.append(
            "Break-even at expiry is the strike "
            f"{'plus' if call else 'minus'} TODAY'S premium: with no implied "
            "volatility for this strike the option's value at the entry "
            "cannot be estimated, so this is not the break-even of an option "
            "bought at the entry.")
    if parts:
        st.caption(" ".join(parts))
