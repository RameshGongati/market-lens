"""Offline tests for the Stage E export rewrite.

Verifies that both exporters handle BOTH result shapes (Demand/Supply with
its LIST of zone dicts, and Trend Following) without raising — in particular
the pre-refactor crash ``'list' object has no attribute 'items'`` must be
gone even when the caller passes a list instead of a mapping.

openpyxl / reportlab generate real files into a temp-redirected exports dir;
no network access is needed anywhere.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import utils.export as export_mod
from pdf_reader import pdf_text
from utils.export import (
    _last_cross_text,
    _normalise_results,
    export_to_excel,
    export_to_pdf,
    get_export_dir,
    is_trend_following_result,
)


# ---------------------------------------------------------------------------
# Fixtures — sample results in both shapes
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _redirect_exports_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Write export files into a per-test temp dir, not Windows Downloads or
    the user's home.  Patches the resolver so every export lands in tmp."""
    monkeypatch.setattr(export_mod, "get_export_dir", lambda: tmp_path)
    yield


def _zone(**overrides: Any) -> dict[str, Any]:
    base = {
        "zone_type": "DBR",
        "category": "demand",
        "proximal": 1178.0,
        "distal": 1121.0,
        "odd_score": 6.0,
        "zone_strength": "Strong",
        "entry_recommendation": "Buy near proximal",
        "is_tradeable": True,
        "trend_at_zone": "UP",
        "ema20_enhancer": True,
        "fib_confluence": False,
        "mid": 1149.5,
        "top": 1178.0,
        "bottom": 1121.0,
    }
    base.update(overrides)
    return base


@pytest.fixture
def ds_result() -> dict[str, Any]:
    """Demand/Supply-shaped result — all_zones is a LIST of zone dicts."""
    return {
        "symbol": "RELIANCE.NS",
        "current_price": 1200.50,
        "change_pct": -0.95,
        "change": -11.5,
        "status": "bullish",
        "strength": "Strong",
        "trend": "UP",
        "summary": "Trend: UP | Showing 2 key zones (of 14 detected) | price near fresh demand",
        "all_zones": [_zone(), _zone(zone_type="RBD", category="supply",
                                     proximal=1290.0, distal=1320.0,
                                     is_tradeable=False)],
        "all_zones_count": 14,
        "nearest_demand": _zone(),
        "nearest_supply": None,
        "demand_zones": [_zone()],
        "supply_zones": [],
        "stock_id": 1,
        "exchange": "NSE",
    }


@pytest.fixture
def tf_result() -> dict[str, Any]:
    """Trend Following-shaped result."""
    return {
        "strategy": "Trend Following",
        "symbol": "INFY.NS",
        "current_price": 1500.25,
        "change_pct": 1.2,
        "change": 17.8,
        "trend": "UP",
        "signal": "BUY",
        "last_cross": {"type": "golden", "candles_ago": 8, "price": 1450.0},
        "sma_fast_now": 1480.5,
        "sma_slow_now": 1440.2,
        "status": "bullish",
        "strength": "Strong",
        "summary": "Trend Following | UP | BUY (golden cross 8 candles ago) | 50SMA above 200SMA",
        "stock_id": 2,
        "exchange": "NSE",
    }


# ---------------------------------------------------------------------------
# is_trend_following_result — shape detection
# ---------------------------------------------------------------------------

def test_detect_tf_result(tf_result: dict) -> None:
    assert is_trend_following_result(tf_result) is True


def test_detect_ds_result(ds_result: dict) -> None:
    assert is_trend_following_result(ds_result) is False


def test_detect_empty_result_is_not_tf() -> None:
    assert is_trend_following_result({}) is False


def test_detect_legacy_result_without_strategy_key() -> None:
    """Old cached results have no 'strategy' key — treated as D/S shape."""
    assert is_trend_following_result({"status": "neutral"}) is False


# ---------------------------------------------------------------------------
# _normalise_results — mapping/list duality
# ---------------------------------------------------------------------------

def test_normalise_passes_dict_through(ds_result: dict) -> None:
    m = {"RELIANCE": ds_result}
    assert _normalise_results(m) is m


def test_normalise_converts_list_keyed_by_symbol(ds_result: dict, tf_result: dict) -> None:
    out = _normalise_results([ds_result, tf_result])
    assert set(out) == {"RELIANCE", "INFY"}  # exchange suffix stripped


def test_normalise_handles_missing_symbol() -> None:
    out = _normalise_results([{"status": "neutral"}])
    assert list(out) == ["STOCK_1"]


def test_normalise_empty_list() -> None:
    assert _normalise_results([]) == {}


# ---------------------------------------------------------------------------
# _last_cross_text
# ---------------------------------------------------------------------------

def test_last_cross_text_full(tf_result: dict) -> None:
    text = _last_cross_text(tf_result)
    assert "Golden cross" in text
    assert "8 candles ago" in text


def test_last_cross_text_no_cross() -> None:
    assert _last_cross_text({"last_cross": {"type": None}}) == "No cross detected"


def test_last_cross_text_missing_key() -> None:
    assert _last_cross_text({}) == "No cross detected"


# ---------------------------------------------------------------------------
# Excel export — both shapes, dict and list inputs
# ---------------------------------------------------------------------------

def test_excel_ds_result_dict_input(ds_result: dict) -> None:
    path = export_to_excel(
        {"RELIANCE": ds_result}, "TestWL", "Demand/Supply Zones",
        trading_type="Short-term Trading",
        primary_strategy="Demand/Supply Zones",
        enhancers=["EMA 20 Confluence"],
    )
    assert path.exists() and path.stat().st_size > 0


def test_excel_ds_result_list_input_does_not_raise(ds_result: dict) -> None:
    """THE regression test: a LIST input (the old dashboard call style) with
    a LIST of zones must not raise 'list' object has no attribute 'items'."""
    path = export_to_excel([ds_result], "TestWL", "Demand/Supply Zones")
    assert path.exists()


def test_excel_tf_result(tf_result: dict) -> None:
    path = export_to_excel(
        {"INFY": tf_result}, "TestWL", "Trend Following (SMA50/EMA20)",
        trading_type="Long-term Investment",
        primary_strategy="Trend Following (SMA50/EMA20)",
        enhancers=[],
    )
    assert path.exists() and path.stat().st_size > 0


def test_excel_tf_list_input(tf_result: dict) -> None:
    path = export_to_excel([tf_result], "TestWL", "Trend Following (SMA50/EMA20)")
    assert path.exists()


def test_excel_ds_zone_rows_present(ds_result: dict) -> None:
    """The Details sheet must contain one row per zone."""
    import openpyxl
    path = export_to_excel({"RELIANCE": ds_result}, "TestWL", "Demand/Supply Zones")
    wb = openpyxl.load_workbook(path)
    ws = wb["Details"]
    # Header + 2 zones
    assert ws.max_row == 3
    assert ws.cell(row=2, column=2).value == "DBR"
    assert ws.cell(row=3, column=2).value == "RBD"


def test_excel_tf_details_sheet(tf_result: dict) -> None:
    import openpyxl
    path = export_to_excel({"INFY": tf_result}, "TestWL", "TF")
    wb = openpyxl.load_workbook(path)
    ws = wb["Details"]
    assert ws.max_row == 2  # header + 1 stock row
    assert ws.cell(row=2, column=2).value == "BUY"


def test_excel_ds_result_with_no_zones(ds_result: dict) -> None:
    """A D/S result whose zone list is empty must still export (placeholder row)."""
    ds_result["all_zones"] = []
    path = export_to_excel({"RELIANCE": ds_result}, "TestWL", "D/S")
    assert path.exists()


def test_excel_result_with_error_shape() -> None:
    """An error-only result (insufficient data) must not crash the export."""
    path = export_to_excel(
        {"GHOST": {"error": "Insufficient data.", "status": "neutral"}},
        "TestWL", "D/S",
    )
    assert path.exists()


def test_excel_with_alerts(ds_result: dict) -> None:
    alerts = [{"id": 1, "stock_id": 1, "analysis_type": "D/S",
               "message": "Price near demand zone", "created_at": "2026-06-09"}]
    path = export_to_excel({"RELIANCE": ds_result}, "TestWL", "D/S", alerts=alerts)
    assert path.exists()


# ---------------------------------------------------------------------------
# PDF export — both shapes, dict and list inputs
# ---------------------------------------------------------------------------

def test_pdf_ds_result_dict_input(ds_result: dict) -> None:
    path = export_to_pdf(
        {"RELIANCE": ds_result}, "TestWL", "Demand/Supply Zones",
        trading_type="Short-term Trading",
        primary_strategy="Demand/Supply Zones",
        enhancers=["Fibonacci Confluence", "EMA 20 Confluence"],
    )
    assert path.exists() and path.stat().st_size > 0


def test_pdf_ds_result_list_input_does_not_raise(ds_result: dict) -> None:
    """THE regression test for PDF: list input + list of zones must not raise."""
    path = export_to_pdf([ds_result], "TestWL", "Demand/Supply Zones")
    assert path.exists()


def test_pdf_tf_result(tf_result: dict) -> None:
    path = export_to_pdf(
        {"INFY": tf_result}, "TestWL", "Trend Following (SMA50/EMA20)",
        trading_type="Long-term Investment",
        primary_strategy="Trend Following (SMA50/EMA20)",
    )
    assert path.exists() and path.stat().st_size > 0


def test_pdf_single_stock_filter(ds_result: dict, tf_result: dict) -> None:
    path = export_to_pdf(
        {"RELIANCE": ds_result, "INFY": tf_result},
        "TestWL", "D/S", symbol_filter="RELIANCE",
    )
    assert path.exists()
    assert "RELIANCE" in path.name


def test_pdf_mixed_shapes_do_not_crash(ds_result: dict, tf_result: dict) -> None:
    """A cached blob mixing both shapes must export without raising."""
    path = export_to_pdf(
        {"RELIANCE": ds_result, "INFY": tf_result}, "MixedWL", "D/S",
    )
    assert path.exists()


def test_pdf_result_with_error_shape() -> None:
    path = export_to_pdf(
        {"GHOST": {"error": "Insufficient data.", "status": "neutral"}},
        "TestWL", "D/S",
    )
    assert path.exists()


def test_pdf_nan_price_does_not_crash(tf_result: dict) -> None:
    """Invalid price values must render as '—', never crash the formatter."""
    tf_result["current_price"] = None
    tf_result["sma_fast_now"] = None
    path = export_to_pdf({"INFY": tf_result}, "TestWL", "TF")
    assert path.exists()


# ---------------------------------------------------------------------------
# get_export_dir — Windows Downloads with home-folder fallback
# ---------------------------------------------------------------------------
# NOTE: these call the top-level-imported get_export_dir (the real function),
# NOT export_mod.get_export_dir which the autouse fixture stubs out. They patch
# the module path constants so resolution is exercised against temp dirs only.

def test_get_export_dir_uses_windows_when_downloads_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the Windows Downloads folder exists, the market-lens subfolder
    under it is returned and created."""
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    win_export = downloads / "market-lens"
    monkeypatch.setattr(export_mod, "_WINDOWS_DOWNLOADS", downloads)
    monkeypatch.setattr(export_mod, "_WINDOWS_EXPORT_DIR", win_export)

    result = get_export_dir()

    assert result == win_export
    assert win_export.is_dir()


def test_get_export_dir_patched_exists_returns_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Literal 'patch Path.exists -> True' variant: forcing the Downloads
    check to pass routes to the Windows export dir."""
    downloads = tmp_path / "Downloads"        # does not physically exist
    win_export = tmp_path / "win" / "market-lens"
    monkeypatch.setattr(export_mod, "_WINDOWS_DOWNLOADS", downloads)
    monkeypatch.setattr(export_mod, "_WINDOWS_EXPORT_DIR", win_export)
    monkeypatch.setattr(export_mod.Path, "exists", lambda self: True)

    result = get_export_dir()

    assert result == win_export
    assert win_export.is_dir()


def test_get_export_dir_falls_back_when_downloads_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the Windows Downloads folder is absent, fall back to the home
    folder location (and create it)."""
    missing = tmp_path / "no_such_mount" / "Downloads"
    fallback = tmp_path / "home-exports"
    monkeypatch.setattr(export_mod, "_WINDOWS_DOWNLOADS", missing)
    monkeypatch.setattr(export_mod, "_FALLBACK_EXPORT_DIR", fallback)

    result = get_export_dir()

    assert result == fallback
    assert fallback.is_dir()


def test_get_export_dir_falls_back_when_windows_mkdir_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the Downloads folder exists but the market-lens subfolder can't be
    created (e.g. a file already sits at that path), fall back gracefully."""
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    clash = downloads / "market-lens"
    clash.write_text("I am a file, not a directory")   # mkdir(exist_ok) will raise
    fallback = tmp_path / "home-exports"
    monkeypatch.setattr(export_mod, "_WINDOWS_DOWNLOADS", downloads)
    monkeypatch.setattr(export_mod, "_WINDOWS_EXPORT_DIR", clash)
    monkeypatch.setattr(export_mod, "_FALLBACK_EXPORT_DIR", fallback)

    result = get_export_dir()

    assert result == fallback
    assert fallback.is_dir()


def test_exports_dir_delegates_to_get_export_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """exports_dir() (used by the settings page) must reflect the resolved
    location, not a stale constant."""
    sentinel = tmp_path / "resolved"
    monkeypatch.setattr(export_mod, "get_export_dir", lambda: sentinel)
    assert export_mod.exports_dir() == sentinel


# ---------------------------------------------------------------------------
# PDF text: rupee sign and "&" (read back out of the generated file)
# ---------------------------------------------------------------------------

def _mm_result() -> dict[str, Any]:
    # "M&M" with a summary carrying every character a Paragraph treats as markup.
    return {
        "symbol": "M&M", "current_price": 3421.0, "change_pct": 1.2,
        "status": "bullish", "strength": "Strong", "trend": "UP",
        "summary": "Trend: UP | P&L <ok> | above 3,400",
        "demand_zones": [_zone(zone_type="DBR", proximal=3400.0, distal=3340.0)],
        "supply_zones": [], "all_zones": [_zone()],
    }


def test_pdf_prints_ampersands_as_typed(tf_result: dict) -> None:
    path = export_to_pdf(
        {"M&M": _mm_result(), "L&T": dict(tf_result, symbol="L&T")},
        "F&O Stocks", "Demand/Supply Zones",
        trading_type="Swing & Positional", primary_strategy="Demand/Supply Zones",
        enhancers=["EMA 20 <Confluence>", "RSI"],
    )
    text = pdf_text(path)

    assert "Watchlist: F&O Stocks" in text
    assert "Trading Type: Swing & Positional" in text
    assert "Enhancers:EMA 20 <Confluence>, RSI" in text.replace(": ", ":")
    assert "M&M \u2014 BUY" in text and "L&T \u2014 BUY" in text   # section headings
    assert "P&L <ok> | above 3,400" in text                    # summary text, whole
    # What the unescaped markup used to print.
    for broken in ("F&O;", "M&M;", "L&T;", "P&L;", "&amp;", "&lt;"):
        assert broken not in text


def test_pdf_has_no_rupee_glyph(tf_result: dict) -> None:
    path = export_to_pdf(
        {"M&M": _mm_result(), "INFY": tf_result}, "TestWL", "Demand/Supply Zones")
    text = pdf_text(path)

    assert "Price (Rs.)" in text                  # summary table header
    assert "Rs. 3,421.00" in text                 # summary cell and price line
    assert "Price: Rs. 3,421.00" in text
    assert "\u20b9" not in text
    # Helvetica has no rupee glyph; reportlab fell back to a symbol font for
    # it, which is the black box. No fallback font may be in the file at all.
    raw = path.read_bytes()
    assert b"ZapfDingbats" not in raw and b"/Symbol" not in raw


def test_rupee_sign_stays_in_excel(ds_result: dict) -> None:
    import openpyxl

    sheet = openpyxl.load_workbook(
        export_to_excel({"RELIANCE": ds_result}, "TestWL", "Demand/Supply Zones")
    )["Summary"]
    assert "Price (\u20b9)" in [cell.value for cell in sheet[1]]
    assert export_mod._fmt_price(1178.0) == "\u20b91,178.00"
    assert export_mod._pdf_plain("\u20b91,178.00") == "Rs. 1,178.00"
    assert export_mod._pdf_markup("M&M at \u20b95") == "M&amp;M at Rs. 5"


def test_pdf_summary_table_fits_the_page_at_worst_case() -> None:
    """The widest row the F&O universe can produce stays inside the margins.

    A4 is 595.27pt wide and the document keeps reportlab's 72pt margins plus
    6pt of frame padding each side: 595.27 - 2 x 78 = 439.27pt for the table.
    """
    from reportlab.platypus import Table, TableStyle

    pad = export_mod._PDF_SUMMARY_PADDING
    widest = ["BAJAJHLDNG", "WAIT", "Demand", "6.5", "Very Strong",
              export_mod._pdf_plain(export_mod._fmt_price(123456.75)), "+12.34%",
              "1,23,456.78", "1,23,456.78", "1,23,456.78", "12.34:1 (!)"]
    no_room = [*widest[:-1], "None strong"]
    table = Table([export_mod._PDF_SUMMARY_HEADER, widest, no_room])
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), export_mod._PDF_SUMMARY_FONT_SIZE),
        ("LEFTPADDING", (0, 0), (-1, -1), pad),
        ("RIGHTPADDING", (0, 0), (-1, -1), pad),
    ]))
    width, _height = table.wrap(439.27, 1000)
    assert len(export_mod._PDF_SUMMARY_HEADER) == len(widest) == 11
    assert width <= 439.27


def test_file_names_survive_awkward_watchlist_names(ds_result: dict) -> None:
    assert export_mod._file_part("F&O Stocks") == "F&O Stocks"
    assert export_mod._file_part("Nifty 50/Bank: A*") == "Nifty 50_Bank_ A_"
    assert export_mod._file_part("") == "export"
    path = export_to_excel({"RELIANCE": ds_result}, "Banks/NBFC", "Demand/Supply Zones")
    assert path.exists() and path.name.startswith("market_lens_Banks_NBFC_")
