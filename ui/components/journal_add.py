"""Add to journal: the form under the options position size.

Once a contract is chosen on the Trade Plan tab, this saves the trade to the
journal. Everything about the plan and the size is copied in for the user
(``analysis.trade_journal.prefill_from_plan``); they type only what they
actually did: the price paid per share, the lots bought and the date.

Three rules shape the code:

- **One form, one save.** Each open form carries a token. The save runs in
  the button's callback, checks that the token is still the form's own and
  not yet used, and the database refuses a second row with the same token.
  After a save the form is replaced by a confirmation, so a second click has
  no button to land on; "Add another" starts a new form with a new token.
- **Nothing here calls ``st.rerun()``.** Callbacks run before the script, so
  the run that follows already shows the outcome (Gotcha 29).
- **The form belongs to one contract.** Its state lives in the plain session
  value ``journal_add_state`` and is started again when another contract or
  another stock is chosen, so a price typed for one strike is never saved
  against another.

A cost above the loss limit is allowed: the user is told, and the entry is
marked as over the limit. This module does not log: a journal entry holds
the user's own money figures.
"""

from __future__ import annotations

import datetime as dt
from typing import Any
from uuid import uuid4

import streamlit as st

from analysis.trade_journal import (
    contract_label,
    entry_errors,
    new_trade,
    prefill_from_plan,
    total_paid,
)
from storage.database import add_journal_trade
from utils.helpers import format_inr

# Plain session value: {"contract", "token", "saved", "errors", "open"}.
_STATE = "journal_add_state"


def _money(amount: float | None) -> str:
    """Rupees in Indian grouping; paise shown only when there are any."""
    if amount is None:
        return "\u2014"
    return format_inr(amount, 0 if float(amount).is_integer() else 2)


def _new_state(contract: tuple[str, str], opened: bool = False) -> dict[str, Any]:
    """A fresh form for *contract*. *opened* draws the section already open."""
    state = {"contract": contract, "token": uuid4().hex, "saved": None,
             "errors": [], "open": opened}
    st.session_state[_STATE] = state
    return state


def _save(token: str, prefill: dict[str, Any]) -> None:
    """Button callback: save the form with this *token*, once.

    A click that arrives after the form was already saved (a double click),
    or for a form that has since been replaced, finds a different token or a
    saved state and does nothing.
    """
    state = st.session_state.get(_STATE)
    if not state or state.get("token") != token or state.get("saved"):
        return
    trade = new_trade(
        prefill,
        price_paid=st.session_state.get(f"jadd_price_{token}") or 0.0,
        lots=st.session_state.get(f"jadd_lots_{token}") or 0,
        entry_date=st.session_state.get(f"jadd_date_{token}") or dt.date.today(),
        is_practice=bool(st.session_state.get(f"jadd_practice_{token}")),
        note=st.session_state.get(f"jadd_note_{token}") or "",
    )
    errors = entry_errors(trade)
    if errors:
        state["errors"] = errors
        return
    try:
        trade_id, _created = add_journal_trade(trade, save_token=token)
    except Exception as exc:        # the message names the error, never the amounts
        state["errors"] = [f"The trade could not be saved ({type(exc).__name__})."]
        return
    state["errors"] = []
    state["saved"] = {"id": trade_id, "trade": trade}


def _another() -> None:
    """Button callback: a fresh form (and token) for the same contract.

    The section stays open: the user asked for the form, so it must not fold
    away under the button they just pressed.
    """
    state = st.session_state.get(_STATE)
    if state:
        _new_state(state["contract"], opened=True)


def render_add_to_journal(symbol: str, plan: dict[str, Any],
                          size: dict[str, Any], today: dt.date) -> None:
    """Draw "Add to journal" for the contract that *size* describes."""
    if not size.get("lot_size"):
        st.caption("Add to journal: the lot size for this expiry is unknown, "
                   "so this trade can only be added by hand on the Trade "
                   "Journal page.")
        return

    contract = (symbol, size["contract"])
    state = st.session_state.get(_STATE)
    if not state or state.get("contract") != contract:
        state = _new_state(contract)

    with st.expander("Add to journal", icon=":material/edit_note:",
                     expanded=bool(state["saved"] or state["errors"]
                                   or state.get("open"))):
        saved = state["saved"]
        if saved:
            trade = saved["trade"]
            lots = trade["lots"]
            st.success(
                f"Saved to the journal: {lots} lot{'' if lots == 1 else 's'} "
                f"of {contract_label(trade)} at "
                f"{format_inr(trade['price_paid'], 2)} a share, "
                f"{_money(total_paid(trade))} in all"
                + (" (practice trade)." if trade["is_practice"] else "."))
            if trade["over_limit"]:
                st.warning(
                    f"This cost {_money(total_paid(trade))}, more than your "
                    f"limit of {_money(trade['loss_limit'])}. It is saved and "
                    "marked as over the limit.")
            st.caption("Close or edit it on the Trade Journal page.")
            st.button("Add another", key="jadd_another", on_click=_another)
            return

        token = state["token"]
        prefill = prefill_from_plan(symbol, plan, size)
        suggested = prefill["suggested_lots"]
        st.caption(
            "Copied from the plan and the size above: the contract, the lot "
            "size, the stock's entry, stop loss and targets, the zone, the "
            "premium shown"
            + (f", the suggested {suggested} lot{'' if suggested == 1 else 's'}"
               if suggested is not None else "")
            + (f" and your limit of {_money(prefill['loss_limit'])}"
               if prefill["loss_limit"] is not None else "")
            + ". Type only what you actually did.")
        with st.form(f"jadd_form_{token}", border=False):
            c1, c2, c3 = st.columns(3)
            with c1:
                st.number_input(
                    "Price paid per share (\u20b9)", min_value=0.0, step=0.05,
                    format="%.2f", value=float(prefill["premium_shown"] or 0.0),
                    key=f"jadd_price_{token}",
                    help="What you actually paid. Starts at the premium shown above.")
            with c2:
                st.number_input(
                    "Lots bought", min_value=1, step=1,
                    value=max(int(suggested or 1), 1), key=f"jadd_lots_{token}",
                    help="Starts at the suggested lots (1 when the size is 0 lots).")
            with c3:
                st.date_input("Date bought", value=today, key=f"jadd_date_{token}",
                              help="Default: today, India time.")
            st.toggle("Practice trade", value=False, key=f"jadd_practice_{token}",
                      help="A practice trade is kept apart from real trades "
                           "in every total on the Trade Journal page.")
            st.text_input("Note (optional)", key=f"jadd_note_{token}")
            if prefill["loss_limit"] is not None:
                st.caption(
                    f"Your limit is {_money(prefill['loss_limit'])}. A cost "
                    "above it is still saved, with a warning, and marked as "
                    "over the limit.")
            st.form_submit_button("Save to journal", key=f"jadd_save_{token}",
                                  on_click=_save, args=(token, prefill))
        for error in state["errors"]:
            st.error(error)
