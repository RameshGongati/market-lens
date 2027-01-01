"""Shared test guards: no test reaches NSE for the ban list or reads real caches.

The F&O ban list is fetched by a scan, by "Load options" and by the alert
monitor, so tests of any of those would otherwise make a real request to NSE
and write the answer into ``~/.market-lens/fno_ban``. A fixture written into
a real cache is served back to the app as NSE's own data (Gotcha 19), so for
EVERY test:

- the ban-list cache and the lot-size cache live in ``tmp_path``;
- the ban-list download is replaced by one that fails at once, which is the
  honest offline answer: the list is "not checked".

Tests of the ban list itself put their own files and fetches in place.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from data import nse_fno_ban, nse_lot_sizes  # noqa: E402


@pytest.fixture(autouse=True)
def _no_real_nse_ban_list(tmp_path, monkeypatch):
    monkeypatch.setattr(nse_fno_ban, "_DISK_CACHE", tmp_path / "fno_ban")
    monkeypatch.setattr(nse_lot_sizes, "_DISK_CACHE", tmp_path / "lot_sizes")
    monkeypatch.setattr(
        nse_fno_ban, "fetch_ban_list",
        lambda now=None, timeout=0: {"ok": False, "trade_date": "", "symbols": [],
                                     "error": "the network is off in tests"})
