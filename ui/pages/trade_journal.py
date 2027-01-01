"""Trade Journal page: bought stock options, what was planned and what was done.

Open trades, closing a trade, closed trades with their profit or loss, a
summary, editing, deleting (with a confirm step), adding a trade by hand and
a CSV download. Every calculation is in ``analysis/trade_journal.py`` (pure
and tested) and every row is in the ``journal_trades`` table; this module
only draws and collects.

Rules that shape the code:

- **No live prices.** Nothing on this page fetches anything. An open trade
  shows what was paid and how long is left, not what it is worth now.
- **Practice and real trades are never mixed.** One switch picks which kind
  the whole page shows, real by default, and the summary is worked out for
  that kind alone.
- **Buttons act through callbacks and nothing calls ``st.rerun()``.** A
  callback runs before the script, so the run that follows already shows the
  new state and no widget further down the page is skipped and reset
  (Gotcha 29).
- **Messages are drawn at page level.** A callback only RECORDS its outcome
  in ``journal_flash``; the page prints it once, at full width, not inside
  the column or form that held the button (Gotcha 30).

This module does not log: journal rows hold the user's own money figures.
The CSV download is the one deliberate way those figures leave the app, and
the page says so beside the button.
"""

from __future__ import annotations

import datetime as dt
from typing import Any
from uuid import uuid4

import pandas as pd
import streamlit as st

from analysis.position_size import clean_money, clean_risk_pct, risk_limit
from analysis.trade_journal import (
    EXIT_REASONS,
    PLAN_LABELS,
    as_date,
    contract_label,
    csv_text,
    days_to_expiry,
    entry_errors,
    exit_errors,
    exit_fields,
    expiry_caution,
    is_open,
    is_over_limit,
    new_trade,
    of_kind,
    profit,
    profit_pct,
    summarise,
    total_paid,
    total_received,
)
from config.preferences import load_preferences
from storage.database import (
    add_journal_trade,
    delete_journal_trade,
    get_journal_trade,
    get_journal_trades,
    update_journal_trade,
)
from ui.components.panels import kv_row, page_title, section_title, spacer, stat_card
from utils.helpers import format_inr
from utils.market_hours import get_current_ist_time

_FLASH = "journal_flash"            # ("success" | "warning" | "error", text)
# Plain session value: the id of the trade whose close form was just refused,
# so that form is drawn open on the next run (None when there is none).
_CLOSE_OPEN = "journal_close_open"
_SHOW_PRACTICE = "journal_show_practice"
_MANUAL = "journal_manual_state"    # plain: {"token", "errors"}
_EDIT_PICK = "journal_edit_pick"
_DELETE_ASK = "journal_delete_ask"  # id of the entry awaiting "Confirm delete"

_WARNING_COLOUR = "#B4791A"
_GAIN_COLOUR = "#16794A"
_LOSS_COLOUR = "#C23B33"
_DASH = "\u2014"


# ------------------------------------------------------------------- display
def _money(amount: Any, decimals: int | None = None) -> str:
    """Rupees in Indian grouping; paise shown only when there are any."""
    if amount is None:
        return _DASH
    if decimals is None:
        decimals = 0 if float(amount).is_integer() else 2
    return format_inr(amount, decimals)


def _signed(amount: float | None) -> str:
    """Profit as "+\u20b91,400", loss as "\u2212\u20b98,590"."""
    if amount is None:
        return _DASH
    sign = "+" if amount > 0 else "\u2212" if amount < 0 else ""
    return sign + _money(abs(amount))


def _pct(value: float | None) -> str:
    if value is None:
        return _DASH
    sign = "+" if value > 0 else "\u2212" if value < 0 else ""
    return f"{sign}{abs(value):.1f}%"


def _level(value: Any) -> str:
    """A stock price level, or a dash when the entry has none."""
    return f"{float(value):,.2f}" if value is not None else _DASH


def _day(value: Any) -> str:
    date = as_date(value)
    return date.strftime("%d %b %Y") if date else _DASH


def _flash(kind: str, text: str) -> None:
    st.session_state[_FLASH] = (kind, text)


# ----------------------------------------------------------------- callbacks
def _go_dashboard() -> None:
    st.session_state.active_page = "dashboard"


def _close_trade(trade_id: int) -> None:
    """Close-form callback: check the exit, then store it."""
    trade = get_journal_trade(trade_id)
    if not trade or not is_open(trade):
        return                      # already closed: a second click does nothing
    typed = dict(
        exit_price=st.session_state.get(f"jclose_price_{trade_id}"),
        exit_date=st.session_state.get(f"jclose_date_{trade_id}"),
        exit_reason=st.session_state.get(f"jclose_reason_{trade_id}"),
        charges=st.session_state.get(f"jclose_charges_{trade_id}"),
    )
    errors = exit_errors(trade, **typed)
    if errors:
        _flash("error", f"{contract_label(trade)} was not closed. " + " ".join(errors))
        # Leave this trade's close form open, so what is missing can be
        # filled in without finding and reopening it.
        st.session_state[_CLOSE_OPEN] = trade_id
        return
    st.session_state.pop(_CLOSE_OPEN, None)
    update_journal_trade(trade_id, exit_fields(**typed))
    closed = get_journal_trade(trade_id)
    _flash("success",
           f"Closed {contract_label(closed)}: {_signed(profit(closed))} "
           f"({_pct(profit_pct(closed))} of the premium paid) after charges.")


def _save_manual(token: str) -> None:
    """Add-by-hand callback: save the form with this *token*, once."""
    state = st.session_state.get(_MANUAL)
    if not state or state.get("token") != token:
        return                      # a replayed click on a form already saved
    value = lambda name: st.session_state.get(f"jman_{name}_{token}")  # noqa: E731
    prefs = load_preferences()
    money = clean_money(prefs.get("trading_money"))
    expiry = as_date(value("expiry"))
    prefill = {
        "source": "manual",
        "symbol": str(value("symbol") or "").strip().upper(),
        "option_type": value("option"),
        "strike": float(value("strike") or 0.0),
        "expiry": expiry.isoformat() if expiry else None,
        "lot_size": int(value("lot_size") or 0),
        "stock_entry": value("stock_entry"),
        "stock_stop_loss": value("stock_stop_loss"),
        "stock_target1": value("stock_target1"),
        "stock_target2": value("stock_target2"),
        # The limit as the settings stand today, so "over the limit" can be
        # recorded for a trade taken without a plan too. None when not set.
        "loss_limit": risk_limit(money, prefs.get("risk_per_trade_pct")),
        "risk_pct": clean_risk_pct(prefs.get("risk_per_trade_pct")) if money else None,
    }
    errors = entry_errors({**prefill, "price_paid": value("price"),
                           "lots": value("lots"), "entry_date": value("date")})
    if errors:
        state["errors"] = errors
        return
    trade = new_trade(prefill, price_paid=value("price"), lots=value("lots"),
                      entry_date=value("date"),
                      is_practice=bool(value("practice")), note=value("note") or "")
    add_journal_trade(trade, save_token=token)
    # A new token gives the next form new widget keys, so it starts empty.
    st.session_state[_MANUAL] = {"token": uuid4().hex, "errors": []}
    text = (f"Added {contract_label(trade)}: {trade['lots']} lot"
            f"{'' if trade['lots'] == 1 else 's'} at "
            f"{_money(trade['price_paid'], 2)}, {_money(total_paid(trade))} in all"
            + (" (practice trade)." if trade["is_practice"] else "."))
    if trade["over_limit"]:
        _flash("warning", text + f" That is more than your limit of "
               f"{_money(trade['loss_limit'])}; it is marked as over the limit.")
    else:
        _flash("success", text)


def _save_edit(trade_id: int) -> None:
    """Edit-form callback: check the changed entry, then store it."""
    trade = get_journal_trade(trade_id)
    if not trade:
        return
    value = lambda name: st.session_state.get(f"jedit_{name}_{trade_id}")  # noqa: E731
    expiry = as_date(value("expiry"))
    bought = as_date(value("date"))
    fields: dict[str, Any] = {
        "symbol": str(value("symbol") or "").strip().upper(),
        "option_type": value("option"),
        "strike": float(value("strike") or 0.0),
        "expiry": expiry.isoformat() if expiry else None,
        "lot_size": int(value("lot_size") or 0),
        "entry_date": bought.isoformat() if bought else None,
        "price_paid": float(value("price") or 0.0),
        "lots": int(value("lots") or 0),
        "is_practice": 1 if value("practice") else 0,
        "note": str(value("note") or "").strip(),
        "stock_entry": value("stock_entry"),
        "stock_stop_loss": value("stock_stop_loss"),
        "stock_target1": value("stock_target1"),
        "stock_target2": value("stock_target2"),
    }
    errors = entry_errors(fields)
    if not is_open(trade):
        if value("reopen"):
            fields.update(exit_date=None, exit_price=None, exit_reason=None,
                          charges=None)
        else:
            typed = dict(exit_price=value("exit_price"), exit_date=value("exit_date"),
                         exit_reason=value("exit_reason"), charges=value("charges"))
            errors += exit_errors({**trade, **fields}, **typed)
            if not errors:
                fields.update(exit_fields(**typed))
    if errors:
        _flash("error", f"Entry #{trade_id} was not changed. " + " ".join(errors))
        return
    # "Over the limit" is judged against the limit COPIED into the entry when
    # it was saved, never against today's settings.
    fields["over_limit"] = 1 if is_over_limit(
        fields["price_paid"], fields["lot_size"], fields["lots"],
        trade.get("loss_limit")) else 0
    update_journal_trade(trade_id, fields)
    _flash("success", f"Entry #{trade_id} saved.")


def _ask_delete(trade_id: int) -> None:
    st.session_state[_DELETE_ASK] = trade_id


def _cancel_delete() -> None:
    st.session_state.pop(_DELETE_ASK, None)


def _confirm_delete(trade_id: int) -> None:
    """Second step of a delete. Only runs for the entry that was asked about."""
    if st.session_state.pop(_DELETE_ASK, None) != trade_id:
        return
    trade = get_journal_trade(trade_id)
    if trade and delete_journal_trade(trade_id):
        st.session_state.pop(_EDIT_PICK, None)
        _flash("success", f"Deleted entry #{trade_id}, {contract_label(trade)}.")


# ---------------------------------------------------------------------- page
def render_trade_journal_page() -> None:
    """The Trade Journal page."""
    today = get_current_ist_time().date()
    left, right = st.columns([3, 1])
    with left:
        page_title("Trade Journal",
                   "Bought stock options: what the plan said and what you did",
                   icon="calendar")
    with right:
        st.button("Back to Dashboard", icon=":material/arrow_back:",
                  use_container_width=True, key="journal_back",
                  on_click=_go_dashboard)

    # Without this the switch below rides up against the title's subtitle.
    spacer(6)

    # Page level, full width: what the last button press did.
    flash = st.session_state.pop(_FLASH, None)
    if flash:
        getattr(st, flash[0])(flash[1])

    trades = get_journal_trades()
    practice = st.toggle(
        "Show practice trades", key=_SHOW_PRACTICE,
        help="Practice trades and real trades are kept apart: this switch "
             "picks which kind the whole page shows. Real trades by default.")
    shown = of_kind(trades, practice)
    other = len(trades) - len(shown)
    st.caption(
        ("Showing PRACTICE trades only. " if practice else "Showing REAL trades only. ")
        + f"{other} {'real' if practice else 'practice'} "
          f"trade{'' if other == 1 else 's'} not shown and not counted. "
          "No live prices are fetched on this page.")

    _render_summary(summarise(trades, practice))
    spacer(8)

    open_trades = [t for t in shown if is_open(t)]
    closed_trades = [t for t in shown if not is_open(t)]
    # Fixed labels: a label that carried a count would change when a trade is
    # closed, and a changed label sends st.tabs back to its first tab.
    tab_open, tab_closed, tab_add, tab_edit = st.tabs(
        ["Open trades", "Closed trades", "Add a trade by hand", "Edit or delete"])
    with tab_open:
        _render_open(open_trades, today, practice)
    with tab_closed:
        _render_closed(closed_trades, practice)
    with tab_add:
        _render_manual_form(today)
    with tab_edit:
        _render_edit(shown, today)

    spacer(8)
    _render_download(shown, practice, today)


def _render_summary(summary: dict[str, Any]) -> None:
    kind = "practice" if summary["practice"] else "real"
    with st.container(border=True):
        section_title(f"Summary of closed {kind} trades",
                      f"{summary['open']} open, not counted")
        cards = st.columns(5)
        total = summary["total"]
        with cards[0]:
            stat_card("Closed trades", str(summary["closed"]),
                      sub=f"{summary['wins']} won, {summary['losses']} lost"
                          + (f", {summary['flat']} level" if summary["flat"] else ""),
                      icon="layers")
        with cards[1]:
            stat_card("Win rate",
                      f"{summary['win_rate']:.0f}%" if summary["win_rate"] is not None
                      else _DASH, sub="wins / closed trades", icon="target")
        with cards[2]:
            stat_card("Average win", _signed(summary["average_win"]),
                      sub="per winning trade", icon="trend_up", tone="bullish")
        with cards[3]:
            stat_card("Average loss", _signed(summary["average_loss"]),
                      sub="per losing trade", icon="trend_down", tone="bearish")
        with cards[4]:
            stat_card("Total", _signed(total) if summary["closed"] else _DASH,
                      sub="after charges", icon="activity",
                      tone="bullish" if total > 0 else "bearish" if total < 0
                      else "neutral")
        if summary["note"]:
            st.info(f"{summary['note']}: {summary['closed']} closed {kind} "
                    f"trade{'' if summary['closed'] == 1 else 's'} so far. "
                    "The figures are shown as a record, not as a result.")
        if not summary["closed"]:
            return
        # Two halves, not three thirds: five columns do not fit in a third
        # of the page, and the Average column was cut off. Exit reasons (up to
        # seven rows) take the left half; the two short tables share the right.
        left, right = st.columns(2)
        for column, heading, key in (
                (left, "Exit reason", "by_reason"),
                (right, "Buy or sell plan", "by_plan"),
                (right, "ODD score", "by_odd")):
            with column:
                st.caption(f"**By {heading[0].lower()}{heading[1:]}**"
                           if heading != "ODD score" else "**By ODD score**")
                st.dataframe(pd.DataFrame([{
                    heading: g["label"],
                    "Trades": g["trades"],
                    "Win rate": f"{g['win_rate']:.0f}%",
                    "Total": _signed(g["total"]),
                    "Average": _signed(g["average"]),
                } for g in summary[key]]), hide_index=True, use_container_width=True)


def _trade_header(trade: dict[str, Any]) -> None:
    """Contract line with the entry number and its markers."""
    marks = []
    if trade.get("is_practice"):
        marks.append("Practice")
    if trade.get("over_limit"):
        marks.append("Over the limit")
    marks.append(PLAN_LABELS.get(trade.get("plan_side") or "", "No plan"))
    section_title(f"#{trade['id']}  {contract_label(trade)}", " \u00b7 ".join(marks))


def _render_open(trades: list[dict[str, Any]], today: dt.date,
                 practice: bool) -> None:
    if not trades:
        st.caption(f"No open {'practice' if practice else 'real'} trades. Add one "
                   "from a stock's Trade Plan tab (Add to journal), or by hand "
                   "in the next tab but one.")
        return
    for trade in trades:
        trade_id = trade["id"]
        with st.container(border=True):
            _trade_header(trade)
            did, plan = st.columns(2)
            with did:
                kv_row("Lots", f"{trade['lots']} ({trade['lot_size']:,} shares a lot)")
                kv_row("Price paid", f"{_money(trade['price_paid'], 2)} a share")
                kv_row("Total paid", _money(total_paid(trade)),
                       tone=_WARNING_COLOUR if trade.get("over_limit") else "")
                kv_row("Bought on", _day(trade["entry_date"]))
                days = days_to_expiry(trade, today)
                kv_row("Days to expiry",
                       f"{days} ({_day(trade['expiry'])})" if days is not None
                       and days >= 0 else f"Expired ({_day(trade['expiry'])})",
                       tone=_WARNING_COLOUR if expiry_caution(trade, today) else "")
            with plan:
                kv_row("Stock entry", _level(trade.get("stock_entry")))
                kv_row("Stock stop loss", _level(trade.get("stock_stop_loss")),
                       tone=_LOSS_COLOUR if trade.get("stock_stop_loss") is not None else "")
                kv_row("Stock Target 1", _level(trade.get("stock_target1")),
                       tone=_GAIN_COLOUR if trade.get("stock_target1") is not None else "")
                kv_row("Stock Target 2", _level(trade.get("stock_target2")),
                       tone=_GAIN_COLOUR if trade.get("stock_target2") is not None else "")
                zone = " ".join(str(part) for part in (
                    trade.get("zone_type"),
                    f"ODD {trade['odd_score']:g}" if trade.get("odd_score") is not None else "",
                    trade.get("timeframe")) if part)
                kv_row("Zone", zone or _DASH)
            caution = expiry_caution(trade, today)
            if caution:
                st.warning(caution)
            if trade.get("over_limit"):
                st.caption(f"Cost more than the limit at the time "
                           f"({_money(trade.get('loss_limit'))}).")
            if trade.get("note"):
                st.caption(f"Note: {trade['note']}")
            with st.expander("Close this trade",
                             expanded=st.session_state.get(_CLOSE_OPEN) == trade_id):
                with st.form(f"jclose_form_{trade_id}", border=False):
                    c1, c2, c3, c4 = st.columns(4)
                    with c1:
                        # Starts EMPTY, like the reason: a form that began
                        # at 0 and "Target 1" saved a total loss marked as a
                        # target hit when the button was pressed by mistake.
                        st.number_input(
                            "Price received per share (\u20b9)", min_value=0.0,
                            step=0.05, format="%.2f", value=None,
                            placeholder="Type the price",
                            key=f"jclose_price_{trade_id}",
                            help="Type 0 for an option that expired worthless. "
                                 "Left empty, the trade is not closed.")
                    with c2:
                        st.date_input("Date closed", value=today,
                                      key=f"jclose_date_{trade_id}")
                    with c3:
                        st.selectbox("Reason", EXIT_REASONS, index=None,
                                     placeholder="Choose a reason",
                                     key=f"jclose_reason_{trade_id}")
                    with c4:
                        st.number_input(
                            "Total charges (\u20b9, optional)", min_value=0.0,
                            step=1.0, format="%.2f", value=None,
                            key=f"jclose_charges_{trade_id}",
                            help="Brokerage and taxes for the buy and the sell "
                                 "together. Left blank counts as 0.")
                    st.form_submit_button("Close trade", key=f"jclose_save_{trade_id}",
                                          on_click=_close_trade, args=(trade_id,))


def _render_closed(trades: list[dict[str, Any]], practice: bool) -> None:
    if not trades:
        st.caption(f"No closed {'practice' if practice else 'real'} trades yet.")
        return
    st.dataframe(pd.DataFrame([{
        "#": t["id"],
        "Contract": contract_label(t),
        "Lots": t["lots"],
        "Bought": _day(t["entry_date"]),
        "Price paid": _money(t["price_paid"], 2),
        "Total paid": _money(total_paid(t)),
        "Sold": _day(t["exit_date"]),
        "Price received": _money(t["exit_price"], 2),
        "Total received": _money(total_received(t)),
        "Reason": t["exit_reason"],
        "Charges": _money(t.get("charges") or 0),
        "Profit or loss": _signed(profit(t)),
        "% of premium": _pct(profit_pct(t)),
        "Over the limit": "Yes" if t.get("over_limit") else "",
        "Note": t.get("note") or "",
    } for t in trades]), hide_index=True, use_container_width=True)
    st.caption("Profit or loss = total received \u2212 total paid \u2212 charges. "
               "The percentage is of the premium paid.")


def _contract_inputs(prefix: str, suffix: Any, trade: dict[str, Any] | None,
                     today: dt.date) -> None:
    """The fields shared by the add-by-hand form and the edit form.

    Keys are ``{prefix}_{field}_{suffix}``. *trade* supplies the starting
    values when editing; a new entry starts empty, and its lot size is typed
    by the user: a lot size is never guessed.
    """
    t = trade or {}
    key = lambda name: f"{prefix}_{name}_{suffix}"  # noqa: E731
    c1, c2, c3, c4, c5 = st.columns(5)
    with c1:
        st.text_input("Symbol", value=t.get("symbol", ""), key=key("symbol"),
                      placeholder="e.g. INFY")
    with c2:
        st.selectbox("Option", ["CE", "PE"],
                     index=1 if t.get("option_type") == "PE" else 0,
                     key=key("option"), help="CE = call, PE = put.")
    with c3:
        st.number_input("Strike", min_value=0.0, step=5.0, format="%.2f",
                        value=t.get("strike"), key=key("strike"))
    with c4:
        st.date_input("Expiry", value=as_date(t.get("expiry")), key=key("expiry"))
    with c5:
        st.number_input("Lot size (shares)", min_value=1, step=1,
                        value=t.get("lot_size"), key=key("lot_size"),
                        help="From the contract note or NSE's lot list. It is "
                             "not filled in for you.")
    d1, d2, d3, d4 = st.columns(4)
    with d1:
        st.date_input("Date bought", value=as_date(t.get("entry_date")) or today,
                      key=key("date"))
    with d2:
        st.number_input("Price paid per share (\u20b9)", min_value=0.0, step=0.05,
                        format="%.2f", value=t.get("price_paid"), key=key("price"))
    with d3:
        st.number_input("Lots bought", min_value=1, step=1,
                        value=int(t.get("lots") or 1), key=key("lots"))
    with d4:
        st.toggle("Practice trade", value=bool(t.get("is_practice")),
                  key=key("practice"),
                  help="Kept apart from real trades in every total.")
    st.caption("The stock's levels, if there were any (optional):")
    s1, s2, s3, s4 = st.columns(4)
    for column, label, name in (
            (s1, "Stock entry", "stock_entry"), (s2, "Stock stop loss", "stock_stop_loss"),
            (s3, "Stock Target 1", "stock_target1"), (s4, "Stock Target 2", "stock_target2")):
        with column:
            st.number_input(label, min_value=0.0, step=0.05, format="%.2f",
                            value=t.get(name), key=key(name))
    st.text_input("Note (optional)", value=t.get("note", ""), key=key("note"))


def _render_manual_form(today: dt.date) -> None:
    state = st.session_state.get(_MANUAL)
    if not state:
        state = st.session_state[_MANUAL] = {"token": uuid4().hex, "errors": []}
    token = state["token"]
    st.caption("For a trade taken without a plan. A trade taken from a plan "
               "is better added from the stock's Trade Plan tab, which copies "
               "the plan's numbers in.")
    with st.form(f"jman_form_{token}", border=False):
        _contract_inputs("jman", token, None, today)
        st.form_submit_button("Add to journal", key=f"jman_save_{token}",
                              on_click=_save_manual, args=(token,))
    for error in state["errors"]:
        st.error(error)


def _render_edit(trades: list[dict[str, Any]], today: dt.date) -> None:
    if not trades:
        st.caption("Nothing to edit yet.")
        return
    by_id = {t["id"]: t for t in trades}
    # A pick left over from the other kind of trade, or for a deleted entry,
    # is forgotten so the selector starts from its first option.
    if st.session_state.get(_EDIT_PICK) not in by_id:
        st.session_state.pop(_EDIT_PICK, None)
    trade_id = st.selectbox(
        "Entry", list(by_id), key=_EDIT_PICK,
        format_func=lambda i: (f"#{i}  {contract_label(by_id[i])}  \u00b7  "
                               f"{'open' if is_open(by_id[i]) else 'closed'}"))
    trade = by_id[trade_id]
    closed = not is_open(trade)
    if trade.get("source") == "plan":
        st.caption(
            "Copied from the plan when this was saved, and not changed by "
            f"later scans or settings: {trade.get('zone_type') or 'zone'}"
            + (f", ODD {trade['odd_score']:g}" if trade.get("odd_score") is not None else "")
            + (f", {trade['timeframe']}" if trade.get("timeframe") else "")
            + f"; premium shown {_money(trade.get('premium_shown'), 2)}"
            + (f"; suggested lots {trade['suggested_lots']}"
               if trade.get("suggested_lots") is not None else "")
            + (f"; limit {_money(trade.get('loss_limit'))}"
               if trade.get("loss_limit") is not None else "") + ".")
    with st.form(f"jedit_form_{trade_id}", border=False):
        _contract_inputs("jedit", trade_id, trade, today)
        if closed:
            st.caption("The exit:")
            e1, e2, e3, e4 = st.columns(4)
            with e1:
                st.number_input("Price received per share (\u20b9)", min_value=0.0,
                                step=0.05, format="%.2f",
                                value=float(trade.get("exit_price") or 0.0),
                                key=f"jedit_exit_price_{trade_id}")
            with e2:
                st.date_input("Date closed", value=as_date(trade.get("exit_date")),
                              key=f"jedit_exit_date_{trade_id}")
            with e3:
                reason = trade.get("exit_reason")
                st.selectbox("Reason", EXIT_REASONS,
                             index=EXIT_REASONS.index(reason)
                             if reason in EXIT_REASONS else len(EXIT_REASONS) - 1,
                             key=f"jedit_exit_reason_{trade_id}")
            with e4:
                st.number_input("Total charges (\u20b9)", min_value=0.0, step=1.0,
                                format="%.2f", value=float(trade.get("charges") or 0.0),
                                key=f"jedit_charges_{trade_id}")
            st.checkbox("Reopen this trade (remove the exit)",
                        key=f"jedit_reopen_{trade_id}")
        st.form_submit_button("Save changes", key=f"jedit_save_{trade_id}",
                              on_click=_save_edit, args=(trade_id,))

    if st.session_state.get(_DELETE_ASK) == trade_id:
        st.warning(f"Delete entry #{trade_id}, {contract_label(trade)}, for "
                   "good? This cannot be undone.")
        yes, no, _rest = st.columns([1, 1, 3])
        with yes:
            st.button("Confirm delete", key=f"jdel_yes_{trade_id}", type="primary",
                      use_container_width=True, on_click=_confirm_delete,
                      args=(trade_id,))
        with no:
            st.button("Keep it", key=f"jdel_no_{trade_id}",
                      use_container_width=True, on_click=_cancel_delete)
    else:
        st.button("Delete this entry", key=f"jdel_ask_{trade_id}",
                  icon=":material/delete:", on_click=_ask_delete, args=(trade_id,))


def _render_download(trades: list[dict[str, Any]], practice: bool,
                     today: dt.date) -> None:
    kind = "practice" if practice else "real"
    with st.container(border=True):
        section_title("Download", f"{len(trades)} {kind} "
                                  f"trade{'' if len(trades) == 1 else 's'}")
        st.download_button(
            "Download as CSV", data=csv_text(trades),
            file_name=f"trade_journal_{kind}_{today.strftime('%Y%m%d')}.csv",
            mime="text/csv", icon=":material/download:", key="journal_csv",
            disabled=not trades)
        st.caption(
            "The file contains your money figures: prices paid and received, "
            "totals, your loss limit, charges and profit or loss. It is saved "
            "wherever your browser puts downloads. Keep it somewhere private.")
