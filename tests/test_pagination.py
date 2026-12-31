"""Pagination bar: the chosen page size and page must survive every click.

The regression these exist for: the rows-per-page selector kept its value
under its own widget key, and the page buttons called ``st.rerun()`` before
that selector was drawn. Streamlit discards the state of a widget a run does
not draw (Gotcha 29), so choosing 100 rows and pressing the next-page arrow
showed rows 21-40 at the default size of 20.

These drive the real bar through Streamlit's own test runner, because the
bug is in how widget state behaves, which a pure function cannot show.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ui.components import panels  # noqa: E402


def _app() -> None:
    """A 224-row table, the size of the F&O scan, with one widget below it.

    The "show" box stands in for leaving the page and coming back; the text
    box below the bar stands in for any widget drawn after it.
    """
    import streamlit as st

    from ui.components.panels import page_slice, pagination_bar

    if st.checkbox("show", value=True, key="show"):
        start, end = page_slice(224, "t", default_size=20)
        st.text(f"rows {start + 1}-{end}")
        pagination_bar(224, "t", (10, 20, 30, 50, 75, 100), 20)
        st.text_input("below", key="below")


@pytest.fixture
def at() -> AppTest:
    return AppTest.from_function(_app).run()


def _rows(at: AppTest) -> str:
    return at.text[0].value


def _press(at: AppTest, label: str) -> AppTest:
    return next(b for b in at.button if b.label == label).click().run()


def test_default_is_the_first_twenty_rows(at):
    assert _rows(at) == "rows 1-20"
    assert at.selectbox[0].value == 20


def test_chosen_size_survives_the_next_page_arrow(at):
    at.selectbox[0].select(100).run()
    assert _rows(at) == "rows 1-100"

    # 224 rows at 100 a page: page 2 is rows 101-200, page 3 is 201-224.
    _press(at, "\u203a")
    assert _rows(at) == "rows 101-200"
    assert at.selectbox[0].value == 100          # the selector agrees
    _press(at, "\u203a")
    assert _rows(at) == "rows 201-224"
    assert at.selectbox[0].value == 100


def test_chosen_size_survives_a_numbered_page_and_the_back_arrow(at):
    at.selectbox[0].select(50).run()             # 5 pages: 1-50 ... 201-224
    _press(at, "3")
    assert _rows(at) == "rows 101-150"
    _press(at, "\u2039")
    assert _rows(at) == "rows 51-100"
    assert at.selectbox[0].value == 50


def test_size_and_page_survive_leaving_the_page_and_coming_back(at):
    at.selectbox[0].select(50).run()
    _press(at, "2")
    assert _rows(at) == "rows 51-100"

    at.checkbox[0].uncheck().run()               # the bar is not drawn at all
    assert not at.selectbox
    at.checkbox[0].check().run()
    assert _rows(at) == "rows 51-100"
    assert at.selectbox[0].value == 50


def test_a_page_click_does_not_wipe_a_widget_drawn_below_the_bar(at):
    at.text_input[0].set_value("kept").run()
    _press(at, "\u203a")
    assert _rows(at) == "rows 21-40"
    assert at.text_input[0].value == "kept"


def test_raising_the_size_clamps_a_page_that_no_longer_exists(at):
    _press(at, "12")                             # last page at 20 a page
    assert _rows(at) == "rows 221-224"
    at.selectbox[0].select(100).run()            # only 3 pages now
    assert _rows(at) == "rows 201-224"
    assert at.session_state["t_page"] == 3


def test_page_state_ignores_a_bad_saved_value(monkeypatch):
    # Pure reading of the two keys: (per_page, pages, page).
    state: dict = {}
    monkeypatch.setattr(panels.st, "session_state", state)
    assert panels._page_state(224, "t", 20) == (20, 12, 1)
    state.update({"t_size": 100, "t_page": 9})
    assert panels._page_state(224, "t", 20) == (100, 3, 3)      # clamped
    state.update({"t_size": 0, "t_page": "x"})
    assert panels._page_state(224, "t", 20) == (20, 12, 1)      # falls back
    assert panels._page_state(0, "t", 20) == (20, 1, 1)         # empty table
