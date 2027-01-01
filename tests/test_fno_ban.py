"""F&O ban list and expiry week: the reader, the dates and where they show.

No test here reaches NSE. ``tests/conftest.py`` moves the ban-list cache and
the lot-size cache into ``tmp_path`` and switches the download off for every
test; the tests that exercise the download put a hand-made NSE session in
its place.

The file texts are NSE's own, byte for byte, as read on 2027-01-01:
``fo_secban_04012027.csv`` (one stock), ``fo_secban_29122026.csv`` (five)
and ``fo_secban_17112026.csv`` (the empty list, said as "NIL").

Dates used (2027 holiday table in ``utils/market_hours.py``):
Fri 1 Jan and Mon 4 Jan 2027 are trading days; Tue 26 Jan (Republic Day)
and Fri 26 Mar 2027 are holidays.
"""

from __future__ import annotations

import datetime as dt
import inspect
import json
import re
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import alert_monitor  # noqa: E402
import ui.components.option_sizing as sizing_ui  # noqa: E402
import ui.pages.analysis_results as results_page  # noqa: E402
import ui.pages.dashboard as dashboard  # noqa: E402
import ui.pages.market_overview as overview  # noqa: E402
from alerts.telegram import format_zone_alert  # noqa: E402
from analysis import expiry_week as ew  # noqa: E402
from analysis.trade_plan import (  # noqa: E402
    attach_trade_plan, build_trade_plan, plan_for_zone,
)
from config import alert_settings  # noqa: E402
from config import preferences as prefs_mod  # noqa: E402
from data import nse_fno_ban as ban  # noqa: E402
from data import nse_indices  # noqa: E402
from data import nse_lot_sizes as lots_mod  # noqa: E402
from research_engine import trade_lab  # noqa: E402
from storage import database as db  # noqa: E402
from utils import market_hours  # noqa: E402

# The real download, kept before conftest's per-test stub replaces it.
REAL_FETCH = ban.fetch_ban_list

ONE = "Securities in Ban For Trade Date 04-JAN-2027:\n1,SAIL\n"
FIVE = ("Securities in Ban For Trade Date 29-DEC-2026:\n1,AMBUJACEM\n"
        "2,BANDHANBNK\n3,KAYNES\n4,MANAPPURAM\n5,SAIL\n")
NIL = "Securities in Ban For Trade Date 17-NOV-2026: NIL\n"
# What NSE answers for a file that does not exist (status 404), cut short.
HTML_PAGE = ('<!DOCTYPE html>\r\n<html lang="en">\r\n\r\n<head>\r\n    '
             '<meta charset="UTF-8">\r\n</head>\r\n<body>Resource not found'
             '</body>\r\n</html>\r\n')

FRI_MORNING = dt.datetime(2027, 1, 1, 10, 0)     # session open
FRI_EVENING = dt.datetime(2027, 1, 1, 21, 30)    # after the close
SATURDAY = dt.datetime(2027, 1, 2, 11, 0)
MON_MORNING = dt.datetime(2027, 1, 4, 10, 0)
TUE_MORNING = dt.datetime(2027, 1, 5, 10, 0)

FRI, MON, TUE = dt.date(2027, 1, 1), dt.date(2027, 1, 4), dt.date(2027, 1, 5)

LOTS_CSV = (
    "UNDERLYING                          ,SYMBOL    ,JAN-27     ,FEB-27     ,MAR-27     \n"
    "NIFTY 50                            ,NIFTY     ,65         ,65         ,65         \n"
    "Derivatives on Individual Securities,Symbol    ,JAN-27     ,FEB-27     ,MAR-27     \n"
    "INFOSYS LIMITED                     ,INFY      ,400        ,500        ,500        \n"
    "MAHINDRA & MAHINDRA LTD             ,M&M       ,200        ,200        ,200        \n"
    "STEEL AUTHORITY OF INDIA            ,SAIL      ,4700       ,4700       ,4700       \n"
)
# Stocks with listed options in these tests. NOOPT stands for any stock
# that has none.
FNO = frozenset({"SAIL", "INFY", "M&M"})


@pytest.fixture(autouse=True)
def _private_files(tmp_path, monkeypatch):
    """Fixed F&O membership, and preferences and the database in tmp_path."""
    monkeypatch.setattr(ban, "_fno_watchlist", lambda: FNO)
    monkeypatch.setattr(prefs_mod, "_APP_DIR", tmp_path)
    monkeypatch.setattr(prefs_mod, "_PREFS_FILE", tmp_path / "user_preferences.json")
    monkeypatch.setattr(db, "_APP_DIR", tmp_path)
    monkeypatch.setattr(db, "_DB_PATH", tmp_path / "market_lens.db")
    db.init_db()


def _file(day: dt.date, *symbols: str) -> str:
    """The ban file NSE would publish for *day*: NIL when no symbol is given."""
    head = f"Securities in Ban For Trade Date {day:%d-%b-%Y}".upper().replace(
        "SECURITIES IN BAN FOR TRADE DATE", "Securities in Ban For Trade Date")
    if not symbols:
        return f"{head}: NIL\n"
    return head + ":\n" + "".join(f"{n},{s}\n" for n, s in enumerate(symbols, 1))


def _cache(day: dt.date, *symbols: str, checked_at: dt.datetime | None = None) -> None:
    """Put a list for *day* in the (temporary) cache, as a fetch would."""
    entry = ban.parse_ban_list(_file(day, *symbols))
    assert entry["ok"]
    entry["checked_at"] = (checked_at or dt.datetime(2027, 1, 1, 9, 0)).isoformat()
    ban._write_cache(entry)


def _at(monkeypatch, now: dt.datetime) -> None:
    """Make *now* the time for the ban list and for the pages."""
    for module in (ban, results_page, alert_monitor, sizing_ui):
        monkeypatch.setattr(module, "get_current_ist_time", lambda: now)


# =================================================================== parsing
def test_the_helper_writes_nses_own_text():
    assert _file(MON, "SAIL") == ONE
    assert _file(dt.date(2026, 11, 17)) == NIL
    assert _file(dt.date(2026, 12, 29), "AMBUJACEM", "BANDHANBNK", "KAYNES",
                 "MANAPPURAM", "SAIL") == FIVE


def test_one_stock_is_parsed_with_the_date_the_file_names():
    assert ban.parse_ban_list(ONE) == {
        "ok": True, "error": "", "trade_date": "2027-01-04", "symbols": ["SAIL"]}


def test_several_stocks_are_parsed_in_order():
    parsed = ban.parse_ban_list(FIVE)
    assert parsed["ok"] and parsed["trade_date"] == "2026-12-29"
    assert parsed["symbols"] == ["AMBUJACEM", "BANDHANBNK", "KAYNES",
                                 "MANAPPURAM", "SAIL"]
    # Windows line ends, a byte-order mark, padding and a symbol with "&".
    messy = "\ufeffSecurities in Ban For Trade Date 04-JAN-2027:\r\n1, M&M \r\n2,SAIL\r\n\r\n"
    assert ban.parse_ban_list(messy)["symbols"] == ["M&M", "SAIL"]


def test_the_empty_list_is_valid_only_when_the_file_says_nil():
    assert ban.parse_ban_list(NIL) == {
        "ok": True, "error": "", "trade_date": "2026-11-17", "symbols": []}
    # A header with no stock and no NIL is a cut-off file, not an empty list.
    cut_off = ban.parse_ban_list("Securities in Ban For Trade Date 04-JAN-2027:\n")
    assert cut_off["ok"] is False and cut_off["symbols"] == []
    # NIL followed by a stock contradicts itself.
    assert ban.parse_ban_list(NIL + "1,SAIL\n")["ok"] is False


def test_an_html_error_page_is_not_a_ban_list():
    parsed = ban.parse_ban_list(HTML_PAGE)
    assert parsed["ok"] is False and parsed["symbols"] == []
    assert parsed["error"] == "the ban file does not start with its trade date"
    for nothing in ("", "   \n\n", None):
        assert ban.parse_ban_list(nothing)["ok"] is False


def test_a_wrong_or_missing_date_is_refused():
    for bad in (
        "1,SAIL\n",                                                  # no header
        "Securities in Ban For Trade Date:\n1,SAIL\n",               # no date
        "Securities in Ban For Trade Date 31-FEB-2027:\n1,SAIL\n",   # no such day
        "Securities in Ban For Trade Date 04-JNA-2027:\n1,SAIL\n",   # no such month
        "Securities in Ban For Trade Date 04/01/2027:\n1,SAIL\n",    # another format
        "Securities in Ban For 04-JAN-2027:\n1,SAIL\n",              # another sentence
    ):
        parsed = ban.parse_ban_list(bad)
        assert parsed["ok"] is False and parsed["trade_date"] == "", bad


def test_unexpected_lines_are_refused():
    head = "Securities in Ban For Trade Date 04-JAN-2027:\n"
    for body in ("SAIL\n",               # no serial number
                 "2,SAIL\n",             # serials must start at 1
                 "1,SAIL\n3,KAYNES\n",   # and run on without a gap
                 "1,SAIL,EXTRA\n",       # a third cell
                 "1,SAIL\n2,SAIL\n",     # the same stock twice
                 "1,SAIL\n<html>\n"):    # half a file, half a page
        assert ban.parse_ban_list(head + body)["ok"] is False, body


# ========================================================== which date applies
def test_during_the_session_only_todays_list_applies():
    assert ban.acceptable_dates(FRI_MORNING) == [FRI]
    assert ban.is_current("2027-01-01", FRI_MORNING)
    assert not ban.is_current("2026-12-31", FRI_MORNING)      # yesterday's
    assert not ban.is_current("2027-01-04", FRI_MORNING)      # not yet
    # 15:30 is the close itself; one minute later it has passed.
    assert ban.acceptable_dates(dt.datetime(2027, 1, 1, 15, 30)) == [FRI]
    assert ban.acceptable_dates(dt.datetime(2027, 1, 1, 15, 31)) == [FRI, MON]


def test_after_the_close_the_next_trading_days_list_is_current():
    # Friday evening: Monday's list, over the weekend.
    assert ban.acceptable_dates(FRI_EVENING) == [FRI, MON]
    assert ban.wanted_date(FRI_EVENING) == MON
    assert ban.is_current(MON, FRI_EVENING) and ban.is_current(FRI, FRI_EVENING)
    # On the weekend the session is over: only Monday's list applies.
    for weekend in (SATURDAY, dt.datetime(2027, 1, 3, 23, 0)):
        assert ban.acceptable_dates(weekend) == [MON]
        assert not ban.is_current(FRI, weekend)
    assert ban.acceptable_dates(MON_MORNING) == [MON]


def test_a_holiday_is_skipped_like_a_weekend():
    # Mon 25 Jan 2027 evening: Tue 26 Jan is Republic Day, so Wed 27 Jan.
    assert ban.acceptable_dates(dt.datetime(2027, 1, 25, 18, 0)) == [
        dt.date(2027, 1, 25), dt.date(2027, 1, 27)]
    # On the holiday itself there is no session: only Wednesday's applies.
    assert ban.acceptable_dates(dt.datetime(2027, 1, 26, 12, 0)) == [
        dt.date(2027, 1, 27)]
    # Thu 25 Mar 2027 evening: Fri 26 Mar is a holiday, then the weekend.
    assert ban.acceptable_dates(dt.datetime(2027, 3, 25, 18, 0)) == [
        dt.date(2027, 3, 25), dt.date(2027, 3, 29)]
    assert market_hours.next_trading_day(dt.date(2027, 3, 25)) == dt.date(2027, 3, 29)
    assert market_hours.next_trading_day(FRI) == MON


# =========================================================== the three answers
def test_a_current_list_gives_in_ban_and_not_in_ban():
    _cache(MON, "SAIL")
    view = ban.current_ban_list(MON_MORNING)
    assert view["checked"] is True and view["trade_date"] == MON
    assert ban.ban_status("SAIL", view) == ban.IN_BAN
    assert ban.ban_status("SAIL.NS", view) == ban.IN_BAN      # the Yahoo spelling
    assert ban.ban_status("INFY", view) == ban.NOT_IN_BAN
    assert {ban.IN_BAN, ban.NOT_IN_BAN, ban.NOT_CHECKED} == {
        "in_ban", "not_in_ban", "not_checked"}


def test_a_valid_nil_list_is_not_in_ban():
    _cache(MON)
    view = ban.current_ban_list(MON_MORNING)
    assert view["checked"] is True and view["symbols"] == frozenset()
    assert ban.ban_status("SAIL", view) == ban.NOT_IN_BAN


def test_a_missing_list_is_not_checked():
    view = ban.current_ban_list(MON_MORNING)
    assert view["checked"] is False and view["trade_date"] is None
    assert view["reason"] == "it has not been loaded yet"
    assert ban.ban_status("SAIL", view) == ban.NOT_CHECKED
    assert ban.ban_status("INFY", view) == ban.NOT_CHECKED


def test_a_stale_list_is_not_checked_never_not_in_ban():
    # Monday's list, read on Tuesday. INFY was not in it, and that says
    # nothing about Tuesday: the answer is "not checked" for both stocks.
    _cache(MON, "SAIL")
    view = ban.current_ban_list(TUE_MORNING)
    assert view["checked"] is False and view["symbols"] == frozenset()
    assert view["reason"] == ("the list on this machine is for 04 Jan 2027 "
                              "and no longer applies")
    assert ban.ban_status("INFY", view) == ban.NOT_CHECKED
    assert ban.ban_status("SAIL", view) == ban.NOT_CHECKED


def test_an_unreadable_cache_file_is_not_checked():
    ban._DISK_CACHE.mkdir(parents=True)
    path = ban._DISK_CACHE / "fo_secban.json"
    for junk in ("not json", "[]", json.dumps({"ok": True}),
                 json.dumps({"ok": True, "trade_date": "2027-01-04", "symbols": "SAIL"}),
                 json.dumps({"ok": False, "trade_date": "2027-01-04", "symbols": []})):
        path.write_text(junk, encoding="utf-8")
        view = ban.current_ban_list(MON_MORNING)
        assert view["checked"] is False, junk
        assert ban.ban_status("INFY", view) == ban.NOT_CHECKED


def test_a_failed_fetch_is_not_checked_and_caches_nothing():
    # conftest's stub is a fetch that fails.
    view = ban.refresh_ban_list(MON_MORNING)
    assert view["checked"] is False
    assert view["reason"] == "NSE could not be read (the network is off in tests)"
    assert ban.ban_status("INFY", view) == ban.NOT_CHECKED
    assert not (ban._DISK_CACHE / "fo_secban.json").exists()

    # A stale list plus a failed fetch: still not checked, and the old list
    # is left as it was.
    _cache(FRI, "SAIL")
    view = ban.refresh_ban_list(MON_MORNING)
    assert view["checked"] is False
    assert "01 Jan 2027" in view["reason"] and "could not be read" in view["reason"]
    assert ban._read_cache()["trade_date"] == "2027-01-01"


# ======================================================== refreshing the cache
def _fetches(monkeypatch, *texts: str) -> list[dt.datetime]:
    """Replace the download with one that answers *texts* in turn; count it."""
    answers = list(texts)
    asked: list[dt.datetime] = []

    def fetch(now=None, timeout=0):
        asked.append(now)
        return ban.parse_ban_list(answers.pop(0) if len(answers) > 1 else answers[0])

    monkeypatch.setattr(ban, "fetch_ban_list", fetch)
    return asked


def test_a_current_cache_is_not_fetched_again(monkeypatch):
    asked = _fetches(monkeypatch, _file(MON, "SAIL"))
    assert ban.refresh_ban_list(MON_MORNING)["checked"] is True
    assert len(asked) == 1 and (ban._DISK_CACHE / "fo_secban.json").is_file()
    for _ in range(3):
        assert ban.ban_status("SAIL", ban.refresh_ban_list(MON_MORNING)) == ban.IN_BAN
    assert len(asked) == 1
    # Reading for a page never fetches.
    ban.current_ban_list(MON_MORNING)
    assert len(asked) == 1


def test_a_cache_that_is_no_longer_current_is_fetched_again(monkeypatch):
    _cache(MON, "SAIL")
    asked = _fetches(monkeypatch, _file(TUE))               # Tuesday: NIL
    view = ban.refresh_ban_list(TUE_MORNING)
    assert len(asked) == 1
    assert view["checked"] is True and view["trade_date"] == TUE
    assert ban.ban_status("SAIL", view) == ban.NOT_IN_BAN   # out of the ban


def test_after_the_close_tomorrows_list_is_asked_for_but_not_every_time(monkeypatch):
    # 16:00 Friday: the cache holds Friday's list, checked at 15:50.
    _cache(FRI, "SAIL", checked_at=dt.datetime(2027, 1, 1, 15, 50))
    asked = _fetches(monkeypatch, _file(FRI, "SAIL"), _file(MON, "SAIL", "KAYNES"))
    four = dt.datetime(2027, 1, 1, 16, 0)
    # 10 minutes after the last check: not yet.
    assert ban.refresh_ban_list(four)["trade_date"] == FRI
    assert asked == []
    # 16:20, 30 minutes after: asked, and NSE still has Friday's file. The
    # list stays usable, with its own date.
    view = ban.refresh_ban_list(dt.datetime(2027, 1, 1, 16, 20))
    assert len(asked) == 1 and view["checked"] and view["trade_date"] == FRI
    # 16:40: only 20 minutes since that check.
    ban.refresh_ban_list(dt.datetime(2027, 1, 1, 16, 40))
    assert len(asked) == 1
    # 21:30: asked again, and Monday's list is out.
    view = ban.refresh_ban_list(FRI_EVENING)
    assert len(asked) == 2 and view["trade_date"] == MON
    assert ban.ban_status("KAYNES", view) == ban.IN_BAN
    # Monday's list is the one wanted: nothing more to ask, all weekend.
    for later in (dt.datetime(2027, 1, 1, 23, 0), SATURDAY, MON_MORNING):
        ban.refresh_ban_list(later)
    assert len(asked) == 2


def test_the_alert_monitor_fetches_only_when_the_cache_is_not_current(monkeypatch):
    _cache(FRI, "SAIL", checked_at=dt.datetime(2027, 1, 1, 9, 0))
    asked = _fetches(monkeypatch, _file(MON, "SAIL"))
    # Hours after the last check, after the close: still current, so with
    # upgrade=False nothing is asked.
    assert ban.refresh_ban_list(FRI_EVENING, upgrade=False)["trade_date"] == FRI
    assert asked == []
    assert ban.needs_fetch(ban._read_cache(), FRI_EVENING, upgrade=True) is True
    # Not current (Saturday wants Monday's): asked, once.
    assert ban.refresh_ban_list(SATURDAY, upgrade=False)["trade_date"] == MON
    assert len(asked) == 1


def test_a_fetched_list_that_does_not_apply_never_replaces_one_that_does(monkeypatch):
    _cache(FRI, "SAIL", checked_at=dt.datetime(2027, 1, 1, 15, 0))
    # NSE answers with an old file while tomorrow's is being asked for.
    asked = _fetches(monkeypatch, _file(dt.date(2026, 12, 29), "KAYNES"))
    view = ban.refresh_ban_list(FRI_EVENING)
    assert len(asked) == 1
    assert view["checked"] and view["trade_date"] == FRI
    assert ban._read_cache()["trade_date"] == "2027-01-01"


def test_a_stale_fetch_with_no_cache_is_kept_but_not_checked(monkeypatch):
    _fetches(monkeypatch, FIVE)                              # 29 Dec, on 4 Jan
    view = ban.refresh_ban_list(MON_MORNING)
    assert view["checked"] is False
    assert "29 Dec 2026" in view["reason"]
    assert ban.ban_status("INFY", view) == ban.NOT_CHECKED


# ============================================================== the download
class _Response:
    def __init__(self, status: int, text: str):
        self.status_code, self.text = status, text
        self.headers = {"Last-Modified": "Fri, 01 Jan 2027 15:55:04 GMT"}


class _Session:
    """NSE's archive host, from a dict of path -> text (or an exception)."""

    def __init__(self, pages: dict):
        self.pages, self.asked = pages, []

    def get(self, url, timeout=None):
        assert url.startswith("https://nsearchives.nseindia.in/"), url
        assert timeout == ban._REQUEST_TIMEOUT_SEC
        path = url.removeprefix("https://nsearchives.nseindia.in")
        self.asked.append(path)
        page = self.pages.get(path)
        if isinstance(page, Exception):
            raise page
        return _Response(404, HTML_PAGE) if page is None else _Response(200, page)


def _nse(monkeypatch, pages: dict) -> _Session:
    session = _Session(pages)
    monkeypatch.setattr(
        nse_indices, "create_nse_session",
        lambda timeout=30, attempts=3: (session, "https://www.nseindia.in"))
    return session


CURRENT = "/content/fo/fo_secban.csv"


def test_the_current_file_is_read_through_the_apps_own_session(monkeypatch):
    session = _nse(monkeypatch, {CURRENT: ONE})
    found = REAL_FETCH(MON_MORNING)
    assert found["ok"] and found["trade_date"] == "2027-01-04"
    assert found["symbols"] == ["SAIL"]
    assert found["source"] == "https://nsearchives.nseindia.in" + CURRENT
    assert session.asked == [CURRENT]                       # one request


def test_the_dated_file_is_tried_when_the_current_one_is_for_another_day(monkeypatch):
    # Monday morning and the current file still names Friday.
    session = _nse(monkeypatch, {
        CURRENT: _file(FRI, "SAIL"),
        "/archives/fo/sec_ban/fo_secban_04012027.csv": _file(MON, "SAIL", "KAYNES")})
    found = REAL_FETCH(MON_MORNING)
    assert session.asked == [CURRENT, "/archives/fo/sec_ban/fo_secban_04012027.csv"]
    assert found["trade_date"] == "2027-01-04"
    assert found["symbols"] == ["SAIL", "KAYNES"]


def test_a_dated_file_is_believed_only_for_the_date_inside_it(monkeypatch):
    # The file at Monday's address carries the list of 29 Dec: whatever its
    # name says, it is not Monday's list and is not used.
    session = _nse(monkeypatch, {
        CURRENT: _file(FRI, "SAIL"),
        "/archives/fo/sec_ban/fo_secban_04012027.csv": FIVE})
    found = REAL_FETCH(MON_MORNING)
    assert len(session.asked) == 2
    # What comes back is the current file as read, which is stale ...
    assert (found["trade_date"], found["symbols"]) == ("2027-01-01", ["SAIL"])
    assert not ban.is_current(found["trade_date"], MON_MORNING)
    # ... so through refresh the answer is "not checked", for KAYNES too.
    monkeypatch.setattr(ban, "fetch_ban_list", REAL_FETCH)
    view = ban.refresh_ban_list(MON_MORNING)
    assert view["checked"] is False
    assert ban.ban_status("KAYNES", view) == ban.NOT_CHECKED


def test_a_missing_file_an_error_page_and_a_dead_host_never_raise(monkeypatch):
    # 404 with NSE's HTML page, for the current file and the dated one.
    session = _nse(monkeypatch, {})
    found = REAL_FETCH(MON_MORNING)
    assert found["ok"] is False and found["error"] == "NSE answered HTTP 404"
    assert session.asked == [CURRENT, "/archives/fo/sec_ban/fo_secban_04012027.csv"]
    # Status 200 with an HTML page in the body.
    _nse(monkeypatch, {CURRENT: HTML_PAGE})
    assert REAL_FETCH(MON_MORNING)["ok"] is False
    # The request itself fails.
    _nse(monkeypatch, {CURRENT: ConnectionError("no route to host")})
    found = REAL_FETCH(MON_MORNING)
    assert found["ok"] is False and "no route to host" in found["error"]

    # The session cannot even be made.
    def no_session(timeout=30, attempts=3):
        raise TimeoutError("homepage timed out")

    monkeypatch.setattr(nse_indices, "create_nse_session", no_session)
    assert REAL_FETCH(MON_MORNING)["ok"] is False

    # And through refresh: every one of these is "not checked".
    monkeypatch.setattr(ban, "fetch_ban_list", REAL_FETCH)
    view = ban.refresh_ban_list(MON_MORNING)
    assert view["checked"] is False
    assert ban.ban_status("INFY", view) == ban.NOT_CHECKED


def test_the_real_download_fills_the_temporary_cache(monkeypatch, tmp_path):
    _nse(monkeypatch, {CURRENT: ONE})
    monkeypatch.setattr(ban, "fetch_ban_list", REAL_FETCH)
    view = ban.refresh_ban_list(MON_MORNING)
    assert ban.ban_status("SAIL", view) == ban.IN_BAN
    saved = json.loads((tmp_path / "fno_ban" / "fo_secban.json").read_text("utf-8"))
    assert saved["trade_date"] == "2027-01-04" and saved["symbols"] == ["SAIL"]
    assert saved["checked_at"] == "2027-01-04T10:00:00"
    assert ban._DISK_CACHE == tmp_path / "fno_ban"          # never the real one


# ================================================= stocks without listed options
def test_a_stock_without_listed_options_has_no_ban_information():
    _cache(MON, "SAIL")
    view = ban.current_ban_list(MON_MORNING)
    assert ban.ban_info("NOOPT", view) is None
    assert ban.ban_info("NIFTY", view) is None
    assert ban.ban_info("INFY", view)["state"] == ban.NOT_IN_BAN
    info = ban.ban_info("SAIL", view)
    assert (info["state"], info["trade_date"], info["date_text"]) == (
        ban.IN_BAN, MON, "04 Jan 2027")
    # Not checked is still said for an F&O stock, and never for the other.
    stale = ban.current_ban_list(TUE_MORNING)
    assert ban.ban_info("INFY", stale)["state"] == ban.NOT_CHECKED
    assert ban.ban_info("NOOPT", stale) is None


def test_nses_lot_table_decides_what_has_options_when_it_is_loaded(monkeypatch):
    table = {"ok": True, **lots_mod.parse_market_lots(LOTS_CSV)}
    view = ban.current_ban_list(MON_MORNING)                # nothing cached
    # The saved watchlist calls NEWLIST an F&O stock; NSE's own table of
    # today does not list it, and the table wins. NIFTY is an index.
    monkeypatch.setattr(ban, "_fno_watchlist", lambda: frozenset({"NEWLIST"}))
    assert ban.has_stock_options("NEWLIST", table) is False
    assert ban.has_stock_options("M&M", table) is True
    assert ban.has_stock_options("NIFTY", table) is False
    assert ban.ban_info("NEWLIST", view, table) is None
    # With no table loaded the watchlist is all there is.
    assert ban.has_stock_options("NEWLIST", {"ok": False}) is True
    assert ban.has_stock_options("M&M", {"ok": False}) is False
    # A stock named in a current ban list is in ban whatever the lists say.
    _cache(MON, "ODDONE")
    assert ban.ban_info("ODDONE", ban.current_ban_list(MON_MORNING), table)[
        "state"] == ban.IN_BAN


def test_the_words():
    _cache(MON, "SAIL")
    view = ban.current_ban_list(MON_MORNING)
    info = ban.ban_info("SAIL", view)
    assert ban.ban_title(info) == "In F&O ban for 04 Jan 2027"
    assert ban.ban_warning(info) == (
        "In F&O ban for 04 Jan 2027: new option positions are not allowed. "
        "You can only reduce existing ones.")
    assert ban.ban_summary(["SAIL", "INFY", "NOOPT"], view) == (
        "F&O ban list for 04 Jan 2027: 1 stock listed here is in ban (SAIL).")
    assert ban.ban_summary(["INFY", "M&M"], view) == (
        "F&O ban list for 04 Jan 2027: none of the stocks listed here is in ban.")
    # No stock with listed options: nothing to say at all.
    assert ban.ban_summary(["NOOPT", "OTHER"], view) == ""
    _cache(MON, "SAIL", "M&M")
    assert ban.ban_summary(["SAIL", "M&M", "INFY"], ban.current_ban_list(MON_MORNING)) == (
        "F&O ban list for 04 Jan 2027: 2 stocks listed here are in ban (M&M, SAIL).")
    stale = ban.current_ban_list(TUE_MORNING)
    assert ban.ban_summary(["SAIL", "INFY"], stale) == (
        "F&O ban list not checked: the list on this machine is for 04 Jan 2027 "
        "and no longer applies.")
    assert ban.ban_summary(["NOOPT"], stale) == ""


# ================================================================ expiry week
def test_january_2027_expires_on_monday_the_25th():
    # The last Tuesday of January 2027 is the 26th, Republic Day: the expiry
    # is the previous trading day, Mon 25 Jan. NSE's chain agreed (2027-01-01).
    assert market_hours.last_tuesday_of_month(2027, 1) == dt.date(2027, 1, 26)
    assert not market_hours.is_trading_day(dt.date(2027, 1, 26))
    assert ew.monthly_expiry(2027, 1) == (dt.date(2027, 1, 25), False)
    assert dt.date(2027, 1, 25).strftime("%a") == "Mon"


def test_a_normal_month_expires_on_its_last_tuesday():
    assert ew.monthly_expiry(2027, 2) == (dt.date(2027, 2, 23), False)
    assert ew.monthly_expiry(2027, 3) == (dt.date(2027, 3, 30), False)
    assert ew.monthly_expiry(2026, 12) == (dt.date(2026, 12, 29), False)
    for year, month in ((2027, 2), (2027, 3), (2026, 12)):
        assert ew.monthly_expiry(year, month)[0].weekday() == 1      # Tuesday


def test_the_last_tuesday_rule_has_one_copy():
    for year, month in ((2026, 8), (2026, 9), (2027, 1), (2027, 12)):
        assert trade_lab.last_tuesday_of_month(year, month) == (
            market_hours.last_tuesday_of_month(year, month))
    assert market_hours.last_tuesday_of_month(2026, 8) == dt.date(2026, 8, 25)


def test_seven_days_away_is_expiry_week_and_eight_is_not():
    # Expiry Mon 25 Jan 2027.   25 - 18 = 7 days: inside.   25 - 17 = 8: not.
    seven = ew.expiry_week(dt.date(2027, 1, 18))
    assert seven == {"expiry": dt.date(2027, 1, 25), "days": 7,
                     "expected": False, "in_expiry_week": True}
    eight = ew.expiry_week(dt.date(2027, 1, 17))
    assert (eight["days"], eight["in_expiry_week"]) == (8, False)
    # The expiry day itself is inside; the day after looks to February.
    assert ew.expiry_week(dt.date(2027, 1, 25))["in_expiry_week"] is True
    after = ew.expiry_week(dt.date(2027, 1, 26))
    assert (after["expiry"], after["days"], after["in_expiry_week"]) == (
        dt.date(2027, 2, 23), 28, False)
    # December rolls into the next year:  29 Dec 2026 + 1 -> 25 Jan 2027.
    assert ew.next_monthly_expiry(dt.date(2026, 12, 30)) == (dt.date(2027, 1, 25), False)
    assert ew.PHYSICAL_SETTLEMENT_DAYS == 7


def test_a_year_with_no_holiday_list_gives_an_expected_date():
    assert not market_hours.has_holidays_for_year(2028)
    # Last Tuesday of January 2028, with no holiday list to check it against.
    assert ew.monthly_expiry(2028, 1) == (dt.date(2028, 1, 25), True)
    info = ew.expiry_week(dt.date(2028, 1, 20))
    assert info["expected"] is True and info["in_expiry_week"] is True
    assert ew.expiry_week_text(info) == (
        "Expiry week: monthly stock options are expected to expire on "
        "Tue 25 Jan 2028 (5 days away). The date is not confirmed: there is "
        "no NSE holiday list for 2028 yet.")


def test_the_expiry_words():
    assert ew.expiry_week_text(ew.expiry_week(dt.date(2027, 1, 17))) == ""
    assert ew.expiry_week_notice(ew.expiry_week(dt.date(2027, 1, 17))) == ""
    assert ew.expiry_week_notice(None) == ""
    assert ew.expiry_week_text(ew.expiry_week(dt.date(2027, 1, 20))) == (
        "Expiry week: monthly stock options expire on Mon 25 Jan 2027 (5 days away).")
    assert ew.expiry_week_text(ew.expiry_week(dt.date(2027, 1, 24))) == (
        "Expiry week: monthly stock options expire on Mon 25 Jan 2027 (1 day away).")
    assert ew.expiry_week_notice(ew.expiry_week(dt.date(2027, 1, 25))) == (
        "Expiry week: monthly stock options expire on Mon 25 Jan 2027 (today). "
        "Stock options are physically settled: an in-the-money option held to "
        "expiry means taking or giving delivery of the whole lot.")


def test_the_alert_path_does_not_load_the_research_engine():
    # A fresh interpreter, so other tests' imports cannot hide it.
    code = ("import sys, alert_monitor, alerts.telegram; "
            "bad = [m for m in sys.modules if m.startswith('research_engine')]; "
            "print('LOADED', bad)")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, text=True,
                         capture_output=True, timeout=120)
    assert out.returncode == 0, out.stderr[-600:]
    assert "LOADED []" in out.stdout


# ============================================================== Telegram text
ZONE = {"category": "demand", "zone_type": "DBR", "proximal": 500.0,
        "distal": 490.0, "odd_score": 7.0, "is_tradeable": True,
        "entry_recommendation": "Entry Type 1 (aggressive)"}

BAN_LINE = ("\u26d4 <b>In F&amp;O ban for 04 Jan 2027</b>: new option positions "
            "are not allowed. You can only reduce existing ones.\n")
NOT_CHECKED_LINE = "\u2139\ufe0f F&amp;O ban list not checked.\n"
EXPIRY_LINE = ("\u26a0\ufe0f Expiry week: monthly stock options expire on "
               "Mon 25 Jan 2027 (5 days away). Stock options are physically "
               "settled: an in-the-money option held to expiry means taking or "
               "giving delivery of the whole lot.\n")


def _alert(symbol: str = "SAIL", **extra) -> str:
    result = {"current_price": 502.0, "trend": "UP", "atr14": 12.0,
              "demand_zones": [ZONE], "supply_zones": []}
    plan = plan_for_zone(build_trade_plan(result, "Daily", "1y"), ZONE)
    return format_zone_alert(symbol, 502.0, ZONE, 0.4, "UP", plan=plan, **extra)


def _assert_valid_telegram_html(text: str) -> None:
    """Telegram's HTML mode: every "&" starts an entity, only <b>, balanced."""
    assert not re.search(r"&(?!(amp|lt|gt|quot);)", text), text
    assert text.count("<b>") == text.count("</b>")
    assert "<" not in text.replace("<b>", "").replace("</b>", "")
    assert ">" not in text.replace("<b>", "").replace("</b>", "")


def _info(state: str) -> dict:
    return {"state": state, "trade_date": MON, "date_text": "04 Jan 2027",
            "reason": ""}


def test_an_alert_without_ban_or_expiry_reads_as_before():
    plain = _alert()
    assert "ban" not in plain.lower() and "Expiry week" not in plain
    # Not in ban, and outside expiry week: nothing is added either.
    quiet = _alert(ban=_info(ban.NOT_IN_BAN),
                   expiry=ew.expiry_week(dt.date(2027, 1, 4)))
    strip = lambda text: text.rsplit("\u23f0", 1)[0]          # noqa: E731
    assert strip(quiet) == strip(plain)
    # The plan is still followed directly by the time line.
    assert "not a buy/sell recommendation.\n\n\u23f0" in plain
    _assert_valid_telegram_html(plain)


def test_an_alert_for_a_stock_in_ban_says_so_and_is_still_an_alert():
    text = _alert(ban=_info(ban.IN_BAN))
    assert BAN_LINE in text and "Expiry week" not in text
    # Everything else is still there: the zone, the plan, the time.
    assert "<b>SAIL</b> approaching Demand Zone" in text
    assert "Entry: \u20b9501.20" in text and "Stop loss: \u20b9488.80" in text
    assert text.index("Calculated levels") < text.index(BAN_LINE) < text.index("\u23f0")
    assert f"{BAN_LINE}\n\u23f0" in text
    _assert_valid_telegram_html(text)


def test_an_alert_says_when_the_ban_list_was_not_checked():
    text = _alert(ban=_info(ban.NOT_CHECKED))
    assert NOT_CHECKED_LINE in text and "In F&amp;O ban" not in text
    assert text.count("\n", text.index(NOT_CHECKED_LINE),
                      text.index("\u23f0")) == 2               # one short line
    _assert_valid_telegram_html(text)


def test_an_alert_in_expiry_week_carries_the_expiry_line():
    week = ew.expiry_week(dt.date(2027, 1, 20))
    text = _alert(ban=_info(ban.NOT_IN_BAN), expiry=week)
    assert EXPIRY_LINE in text and "ban" not in text.lower()
    _assert_valid_telegram_html(text)
    both = _alert(ban=_info(ban.IN_BAN), expiry=week)
    assert f"{BAN_LINE}{EXPIRY_LINE}\n\u23f0" in both
    unchecked = _alert(ban=_info(ban.NOT_CHECKED), expiry=week)
    assert f"{NOT_CHECKED_LINE}{EXPIRY_LINE}\n\u23f0" in unchecked


def test_m_and_m_with_both_lines_is_valid_html():
    week = ew.expiry_week(dt.date(2027, 1, 20))
    text = _alert("M&M", ban=_info(ban.IN_BAN), expiry=week)
    assert "<b>M&amp;M</b> approaching Demand Zone" in text
    assert BAN_LINE in text and EXPIRY_LINE in text
    assert "M&M" not in text and "F&O" not in text
    _assert_valid_telegram_html(text)
    _assert_valid_telegram_html(_alert("M&M"))
    _assert_valid_telegram_html(_alert("M&M", ban=_info(ban.NOT_CHECKED)))


# ========================================================== the alert monitor
@pytest.fixture
def monitor(tmp_path, monkeypatch):
    """One monitor cycle over SAIL and NOOPT, both near a demand zone."""
    monkeypatch.setattr(alert_settings, "_CONFIG_PATH", str(tmp_path / "alert_config.json"))
    monkeypatch.setattr(alert_settings.time, "sleep", lambda _s: None)
    alert_settings.save_alert_config({
        "enabled": True,
        "telegram": {"bot_token": "token", "recipients": [{"chat_id": "1"}]},
        "conditions": {"proximity_pct": 1.0, "min_score": 6, "zone_type": "both",
                       "cooldown": "every_approach", "stocks_source": "custom",
                       "custom_stocks": ["SAIL", "NOOPT"]},
        "alert_history": {},
    })

    class _Analyser:
        def analyse(self, symbol, hist, use_fibonacci=False):
            return {"current_price": 502.0, "trend": "UP", "atr14": 12.0,
                    "demand_zones": [ZONE], "supply_zones": [],
                    "nearest_demand": ZONE, "nearest_supply": None}

    class _Source:
        def switch_source(self, name):
            pass

        def get_history(self, *a, **k):  # pragma: no cover - not reached
            return pd.DataFrame()

    sent: list[str] = []
    monkeypatch.setattr(alert_monitor, "DataSourceManager", _Source)
    monkeypatch.setattr(alert_monitor, "DemandSupplyAnalysis", _Analyser)
    monkeypatch.setattr(
        alert_monitor, "fetch_for_trading_type",
        lambda *a, **k: (pd.DataFrame({"Close": [1.0]}),
                         {"used_interval": "1d", "used_period": "1y"}))
    monkeypatch.setattr(
        alert_monitor, "send_to_all_recipients",
        lambda token, recipients, msg: sent.append(msg) or {"sent": ["1"], "failed": []})
    return sent


def _cycle() -> int:
    return alert_monitor._run_cycle(alert_settings.load_alert_config())


def test_the_monitor_still_sends_the_alert_for_a_stock_in_ban(monitor, monkeypatch):
    _at(monkeypatch, MON_MORNING)
    asked = _fetches(monkeypatch, _file(MON, "SAIL"))
    monkeypatch.setattr(alert_monitor, "refresh_ban_list", ban.refresh_ban_list)

    assert _cycle() == 2                                     # both alerts went out
    sail, other = monitor
    assert "<b>SAIL</b>" in sail and BAN_LINE in sail
    assert "Entry: \u20b9501.20" in sail                     # the plan is intact
    # A stock without listed options: no ban line and no expiry line.
    assert "<b>NOOPT</b>" in other
    assert "ban" not in other.lower() and "Expiry week" not in other
    # Once per cycle, however many stocks; and not at all on the next cycle,
    # because the cached list is current.
    assert len(asked) == 1
    assert _cycle() == 2 and len(asked) == 1


def test_the_monitor_says_not_checked_and_adds_the_expiry_line(monitor, monkeypatch):
    # Wed 20 Jan 2027, 5 days before the 25 Jan expiry; NSE cannot be read.
    _at(monkeypatch, dt.datetime(2027, 1, 20, 10, 0))
    calls: list[dict] = []
    real = ban.refresh_ban_list

    def counted(now=None, upgrade=True):
        calls.append({"upgrade": upgrade})
        return real(now, upgrade)

    monkeypatch.setattr(alert_monitor, "refresh_ban_list", counted)
    assert _cycle() == 2
    sail, other = monitor
    assert f"{NOT_CHECKED_LINE}{EXPIRY_LINE}\n\u23f0" in sail
    assert "not checked" not in other and "Expiry week" not in other
    # Asked once in the cycle, and only for a cache that is not current.
    assert calls == [{"upgrade": False}]
    _assert_valid_telegram_html(sail)


# ======================================================= the scan results page
def _scan() -> dict:
    """Three F&O stocks and one without listed options, each with a BUY plan."""
    def stock(price: float) -> dict:
        result = {"current_price": price, "atr14": 12.0, "trend": "UP",
                  "demand_zones": [dict(ZONE, zone_strength="Strong", is_fresh=True,
                                        trade_warning="")],
                  "supply_zones": [], "exchange": "NSE"}
        return attach_trade_plan(result, "Daily", "1y")

    return {"SAIL": stock(502.0), "INFY": stock(503.0), "M&M": stock(504.0),
            "NOOPT": stock(505.0)}


def _results_app() -> None:
    import streamlit as st

    import ui.pages.analysis_results as page

    scan = st.session_state["scan"]
    with st.container(border=True):
        page._render_options_notices(scan)
        page._render_ranked_table(scan)


def _results(scan: dict) -> AppTest:
    at = AppTest.from_function(_results_app)
    at.session_state["scan"] = scan
    at.run()
    assert not at.exception
    return at


def _table(at: AppTest) -> str:
    [table] = [m.value for m in at.markdown if "<table" in m.value]
    return table


def _row(table: str, symbol: str) -> str:
    """The HTML of one stock's row in a results table."""
    [row] = [r for r in table.split("<tr")
             if f">{symbol.replace('&', '&amp;')}</" in r]
    return row


BAN_TAG = ">BAN</span>"


def test_the_results_table_tags_the_stock_in_ban_and_changes_nothing_else(monkeypatch):
    _at(monkeypatch, MON_MORNING)
    _cache(MON, "SAIL")
    scan = _scan()
    at = _results(scan)
    table = _table(at)

    assert table.count(BAN_TAG) == 1
    sail = _row(table, "SAIL")
    assert BAN_TAG in sail and "title='In F&amp;O ban for 04 Jan 2027'" in sail
    # Beside the Action, which is still BUY.
    assert re.search(r">BUY</span><span title='In F&amp;O ban", sail)
    for other in ("INFY", "M&M", "NOOPT"):
        assert BAN_TAG not in _row(table, other)
    assert [c.value for c in at.caption if "ban" in c.value] == [
        "F&O ban list for 04 Jan 2027: 1 stock listed here is in ban (SAIL)."]
    assert not at.warning                                    # not expiry week

    # Same rows, same order, same Actions as with no ban list at all.
    ban._cache_path().unlink()
    plain = _table(_results(scan))
    assert plain.count(BAN_TAG) == 0
    assert plain == table.replace(
        re.search(r"<span title='In F&amp;O ban.*?</span>", table).group(0), "")


def test_a_list_that_was_not_checked_is_said_once_above_the_table(monkeypatch):
    _at(monkeypatch, TUE_MORNING)
    _cache(MON, "SAIL")                                      # yesterday's
    at = _results(_scan())
    assert _table(at).count(BAN_TAG) == 0
    assert [c.value for c in at.caption if "ban" in c.value] == [
        "F&O ban list not checked: the list on this machine is for 04 Jan 2027 "
        "and no longer applies. It is loaded when the analysis is run."]


def test_a_scan_with_no_fno_stock_shows_no_ban_or_expiry_line(monkeypatch):
    _at(monkeypatch, dt.datetime(2027, 1, 20, 10, 0))        # expiry week
    scan = {"NOOPT": _scan()["NOOPT"]}
    at = _results(scan)
    assert not at.warning
    assert not [c.value for c in at.caption if "ban" in c.value.lower()]


def test_expiry_week_is_one_notice_above_the_table_not_one_per_row(monkeypatch):
    _at(monkeypatch, dt.datetime(2027, 1, 20, 10, 0))
    _cache(dt.date(2027, 1, 20))                             # NIL
    at = _results(_scan())
    assert [w.value for w in at.warning] == [
        "Expiry week: monthly stock options expire on Mon 25 Jan 2027 (5 days "
        "away). Stock options are physically settled: an in-the-money option "
        "held to expiry means taking or giving delivery of the whole lot."]
    assert "Expiry week" not in _table(at)
    assert [c.value for c in at.caption if "ban" in c.value] == [
        "F&O ban list for 20 Jan 2027: none of the stocks listed here is in ban."]
    # Eight days before the expiry: no notice.
    _at(monkeypatch, dt.datetime(2027, 1, 17, 10, 0))
    assert not _results(_scan()).warning


def test_a_saved_scan_reopened_later_uses_the_current_list(monkeypatch):
    scan = _scan()
    before = json.dumps(scan, sort_keys=True, default=str)

    # Monday: SAIL is in ban, and the scan is saved as the page saves it.
    _at(monkeypatch, MON_MORNING)
    _cache(MON, "SAIL")
    assert BAN_TAG in _row(_table(_results(scan)), "SAIL")
    db.save_latest_analysis_snapshot(scan, {"last_scan_label": "Mon"})

    # Nothing about the ban went into the results or the saved scan.
    assert json.dumps(scan, sort_keys=True, default=str) == before
    saved = db.load_latest_analysis_snapshot()
    stored = json.dumps(saved, sort_keys=True, default=str).lower()
    assert '"ban' not in stored and "in_ban" not in stored and "secban" not in stored
    reopened = saved["results"]
    assert set(reopened) == set(scan)

    # Tuesday, the saved scan reopened. Monday's list is all there is: the
    # ban is "not checked", and Monday's tag is NOT shown.
    _at(monkeypatch, TUE_MORNING)
    at = _results(reopened)
    assert _table(at).count(BAN_TAG) == 0
    assert any("not checked" in c.value for c in at.caption)

    # Tuesday's list arrives: SAIL is out, M&M is in. The same saved scan
    # now shows Tuesday's ban.
    _cache(TUE, "M&M")
    at = _results(reopened)
    table = _table(at)
    assert BAN_TAG in _row(table, "M&M") and BAN_TAG not in _row(table, "SAIL")
    assert "title='In F&amp;O ban for 05 Jan 2027'" in table
    assert [c.value for c in at.caption if "ban" in c.value] == [
        "F&O ban list for 05 Jan 2027: 1 stock listed here is in ban (M&M)."]


def test_the_ban_is_never_written_where_a_scan_is_stored_or_exported():
    # Looked up when drawing: the modules that build, store and export a
    # result have no business with the ban list.
    for path in (ROOT / "storage" / "database.py", ROOT / "utils" / "export.py",
                 ROOT / "analysis" / "trade_plan.py",
                 ROOT / "analysis" / "demand_supply.py"):
        assert "fno_ban" not in path.read_text(encoding="utf-8"), path.name
    # The scan fetches the list, and does nothing else with it.
    source = inspect.getsource(dashboard.run_scan)
    assert source.count("refresh_ban_list()") == 1
    assert "ban_info" not in source and "ban_status" not in source


def test_a_page_load_never_fetches_the_ban_list(monkeypatch):
    asked = _fetches(monkeypatch, _file(MON, "SAIL"))
    _at(monkeypatch, MON_MORNING)
    _results(_scan())
    AppTest.from_function(_overview_app).run()
    assert asked == []


# ================================================================ the dashboard
def _overview_app() -> None:
    import streamlit as st

    import ui.pages.market_overview as page

    scan = st.session_state.get("scan") or {}
    page._render_scan_overview(scan)
    page._render_opportunity_table(page._top_opportunities(scan))


def test_best_long_and_top_opportunities_tag_the_stock_in_ban(monkeypatch):
    _at(monkeypatch, MON_MORNING)
    _cache(MON, "INFY")
    scan = _scan()
    order = overview._best_by_bias(scan, "bullish", limit=99)
    rows = overview._top_opportunities(scan)

    at = AppTest.from_function(_overview_app)
    at.session_state["scan"] = scan
    at.run()
    assert not at.exception
    page = [m.value for m in at.markdown]

    [best_long] = [m for m in page if ">Best Long<" in m]
    assert best_long.count(BAN_TAG) == 1
    assert re.search(r"INFY<span title='In F&amp;O ban for 04 Jan 2027'", best_long)
    [best_short] = [m for m in page if ">Best Short<" in m]
    assert BAN_TAG not in best_short

    table = _table(at)
    assert table.count(BAN_TAG) == 1
    assert re.search(r">BUY</span><span title='In F&amp;O ban", _row(table, "INFY"))

    # The ban changes no ranking: the same stocks in the same order.
    assert overview._best_by_bias(scan, "bullish", limit=99) == order
    assert overview._top_opportunities(scan) == rows
    assert "INFY" in order


def test_the_tag_is_one_line_of_html_with_the_date_on_hover():
    from ui.components.panels import ban_tag

    tag = ban_tag("In F&O ban for 04 Jan 2027")
    assert "\n" not in tag                                   # Gotcha 23
    assert tag.startswith("<span title='In F&amp;O ban for 04 Jan 2027'")
    assert tag.endswith(BAN_TAG)


# ============================================================ the Trade Plan tab
def _plan_tab() -> None:
    import streamlit as st

    from analysis.trade_plan import attach_trade_plan
    from ui.components.option_sizing import render_option_sizing

    zone = {"category": "demand", "zone_type": "DBR", "proximal": 1300.0,
            "distal": 1280.0, "odd_score": 7.0, "is_fresh": True,
            "is_tradeable": True, "zone_strength": "Strong",
            "entry_recommendation": "Entry Type 1 (aggressive)"}
    result = attach_trade_plan(
        {"current_price": 1310.0, "atr14": 20.0, "trend": "UP",
         "demand_zones": [zone], "supply_zones": []}, "Daily", "1y")
    size = render_option_sizing(st.session_state.get("sym", "SAIL"), result)
    st.text("lots: " + (size["headline"] if size and size.get("ok") else "none"))


@pytest.fixture
def nse(monkeypatch):
    """Hand-made NSE answers for "Load options" (chain and lot sizes)."""
    feb = dt.date(2027, 2, 23)
    strikes = {(feb.isoformat(), strike, side): {
        "ask": 2.0, "ltp": 1.9, "iv": 25.0, "bid": 1.8, "oi": 1000, "volume": 100}
        for strike in (1280.0, 1300.0, 1320.0) for side in ("CE", "PE")}
    chain = {"ok": True, "error": "", "spot": 1310.0,
             "chain_timestamp": "04-Jan-2027 10:00:00", "expiries": [feb],
             "covered_expiries": [feb.isoformat()], "fetch_errors": [],
             "strikes": strikes}
    table = {"ok": True, "error": "", **lots_mod.parse_market_lots(LOTS_CSV)}
    state = {"cached": False}

    def load_lot_sizes(cache_only=False, today=None):
        if cache_only and not state["cached"]:
            return {"ok": False, "lots": {}, "kinds": {}}
        state["cached"] = True
        return table

    monkeypatch.setattr(sizing_ui, "load_lot_sizes", load_lot_sizes)
    monkeypatch.setattr(sizing_ui, "fetch_option_chain", lambda symbol: chain)
    # 10,00,000 x 2% = 20,000.  One lot: 2.00 x 4,700 = 9,400  ->  2 lots.
    prefs_mod.save_preferences({"trading_money": 1000000.0,
                                "risk_per_trade_pct": 2.0})


def _tab(symbol: str = "SAIL") -> AppTest:
    at = AppTest.from_function(_plan_tab)
    at.session_state["sym"] = symbol
    at.run()
    assert not at.exception
    return at


def _press_load(at: AppTest) -> AppTest:
    [button] = [b for b in at.button if b.label == "Load options"]
    at = button.click().run()
    assert not at.exception
    return at


def _drawn(node) -> list[str]:
    """The types of everything under *node*, in the order it was drawn."""
    out: list[str] = []
    for child in getattr(node, "children", {}).values():
        out.append(child.type)
        out += _drawn(child)
    return out


WARNING = ("In F&O ban for 04 Jan 2027: new option positions are not allowed. "
           "You can only reduce existing ones.")


def test_the_trade_plan_tab_warns_in_red_and_leaves_the_lots_alone(nse, monkeypatch):
    _at(monkeypatch, MON_MORNING)
    asked = _fetches(monkeypatch, _file(MON, "SAIL"))

    # Opening the tab fetches nothing and, with nothing cached, says so.
    at = _tab()
    assert asked == [] and not at.error
    assert [c.value for c in at.caption if "ban" in c.value] == [
        "F&O ban list not checked: it has not been loaded yet. Press Load "
        "options to check it."]

    # Load options fetches the list (once) with the chain.
    at = _press_load(at)
    assert len(asked) == 1
    assert [e.value for e in at.error] == [WARNING]
    assert not [c.value for c in at.caption if "not checked" in c.value]
    # The calculation is still on screen and the lots are what they were:
    #   20,000 / (2.00 x 4,700) = 2.13  ->  2 lots.
    assert at.text[0].value == "lots: 2 lots"
    page = " ".join(m.value for m in at.markdown)
    assert "Cost per lot" in page and "9,400" in page and "Total cost" in page
    # The warning is drawn ABOVE the size: before the Load button, the
    # contract selectors and every row of the calculation.
    order = _drawn(at.main)
    assert order.index("error") < order.index("button") < order.index("selectbox")
    assert order.index("error") < order.index("text")
    # And on every later redraw, with the ban read from the cache: the
    # warning, the calculation and the same lots.
    at = at.run()
    assert [e.value for e in at.error] == [WARNING]
    assert at.text[0].value == "lots: 2 lots" and len(asked) == 1
    assert "Total cost" in " ".join(m.value for m in at.markdown)

    # The same stock without the ban: the same lots.
    ban._cache_path().unlink()
    _fetches(monkeypatch, _file(MON))                        # NIL
    clean = _press_load(_tab())
    assert not clean.error and clean.text[0].value == "lots: 2 lots"


def test_the_warning_shows_from_the_cache_before_anything_is_loaded(nse, monkeypatch):
    _at(monkeypatch, MON_MORNING)
    _cache(MON, "SAIL")
    asked = _fetches(monkeypatch, _file(MON, "SAIL"))
    at = _tab()
    assert [e.value for e in at.error] == [WARNING]
    assert asked == []                                       # read from disk
    # A stock that is not in ban gets no warning and no caption.
    other = _tab("INFY")
    assert not other.error
    assert not [c.value for c in other.caption if "ban" in c.value.lower()]


def test_a_list_that_cannot_be_read_is_said_in_a_caption(nse, monkeypatch):
    _at(monkeypatch, MON_MORNING)
    at = _press_load(_tab())                                 # conftest: fetch fails
    assert not at.error
    assert [c.value for c in at.caption if "ban" in c.value] == [
        "F&O ban list not checked: NSE could not be read (the network is off "
        "in tests). Press Load options to try again."]
    assert at.text[0].value == "lots: 2 lots"                # the size is unaffected
