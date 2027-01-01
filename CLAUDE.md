# Market Lens — Claude Code Context

Market Lens is a Streamlit application for Indian equity market analysis (2,374 NSE-listed stocks). It implements the institutional GTF (Trading in the Zone) demand/supply zone methodology: detecting legin-base-legout candlestick patterns (DBR, RBR, RBD, DBD), scoring them with a 7-point ODD trade score, and presenting the top tradeable zones on interactive Plotly charts. A secondary Trend Following strategy (SMA 50/200 crossover) is also available via a two-axis configuration model (Trading Type × Primary Strategy).

A separate **Chart Pattern Scanner** sits alongside the GTF engine — triangles, VCP, range breakouts, flags/pennants and double tops/bottoms, scanned across a watchlist. It is deliberately its OWN pipeline (`analysis/pattern_*`), not an extension of the zone engine: it borrows zone output only as context, and nothing it computes can reach `odd_score`. See *Chart Pattern Scanner* below.

## Tech Stack

- **Runtime:** Python 3.12, Streamlit
- **Data:** yfinance (Yahoo Finance) and jugaad-data (NSE direct) both fully working; 4 other sources scaffolded but not functional
- **Charts:** Plotly (candlestick + volume subplots with zone/SMA/Fibonacci overlays)
- **Storage:** SQLite (`~/.market-lens/market_lens.db`, 9 tables) for watchlists, analysis results, alerts, notes, the last-scan snapshot, the pattern-scan and gap-scan caches and the trade journal; JSON (`~/.market-lens/user_preferences.json`) for preferences
- **Alerts:** Telegram Bot API, config in `config/alert_config.json` (gitignored — holds the bot token)
- **Export:** openpyxl (Excel), reportlab (PDF)
- **Tests:** pytest (878 tests across 39 files)
- **Dependency note:** `jugaad-data` is installed in the venv but MISSING from `requirements.txt` — a fresh `pip install -r requirements.txt` breaks the Jugaad source. Research-only deps (matplotlib, mplfinance, python-docx) live in `requirements-research.txt` and are NOT needed to run the app

## Repo Structure

```
app.py                          # Streamlit entry point, session state, page routing
analysis/
  base.py                       # BaseAnalysis ABC, Status/Strength types
  demand_supply.py              # Orchestrator: detection → scoring → filtering → enrichment
  trend_following.py            # SMA 50/200 golden/death cross strategy
  trade_plan.py                 # M1/M7 entry, stop loss, targets, room to the opposing zone —
                                #   SINGLE SOURCE for the chart lines, Trade Plan panel, scan
                                #   table, exports and Telegram zone alert. Pure; never writes to
                                #   a zone. Misleading cases return no plan + reason (Gotcha 36).
                                #   Also owns setup_zone / setup_row: the ONE zone a stock's
                                #   summary describes (the plan's zone, else the highest score).
                                #   Room with nothing ahead reads "No strong zone ahead" /
                                #   "None strong" (ROOM_NONE_NOTE says why), never "Clear"
  position_size.py              # M31, bought stock OPTIONS only. Pure, no logging. Lots =
                                #   floor(money x risk % / (premium x lot size)); the WHOLE premium
                                #   is the loss. Zero lots is an answer; a missing input (money,
                                #   plan, lot size, price) is "no size" + reason, never an
                                #   estimate. Three Black-Scholes figures are information only
                                #   and never change the lots (assumptions are named constants):
                                #   loss at the stop loss; result at Target 1 reached the same
                                #   day / after 10 / after 20 days (TARGET_DAYS_LATER), measured
                                #   from the option's ESTIMATED VALUE AT THE ENTRY, not today's
                                #   premium, cases at or past expiry skipped; and the break-even
                                #   at expiry, ALSO from that estimated value at the entry (strike
                                #   +/- value at the entry, breakeven_basis "entry"), because the
                                #   plan buys at the entry: from today's premium the warning fired
                                #   on nearly every contract. With no IV it falls back to today's
                                #   premium (basis "premium") and the page says so. target_warning
                                #   is set when a shown case loses or the break-even lies past
                                #   Target 1. See Gotcha 37
  trade_journal.py              # Trade journal arithmetic for BOUGHT STOCK OPTIONS. Pure, no
                                #   logging, whole paise. Profit = received - paid - charges; % is
                                #   of the premium paid. prefill_from_plan COPIES the plan and the
                                #   size into the entry; summarise(trades, practice) never mixes
                                #   practice with real and says "Too few trades to judge yet" under
                                #   20 closed (MIN_TRADES_TO_JUDGE). Also the entry/exit checks
                                #   (exit before entry refused; an EMPTY price or reason is not
                                #   an exit, a typed 0 is), the expiry caution and the CSV.
                                #   See Gotcha 38
  expiry_week.py                # Pure. Monthly stock-option expiry = last Tuesday, moved to
                                #   the previous trading day when that is a holiday (Jan 2027:
                                #   Mon 25 Jan, because Tue 26 Jan is Republic Day). A year with
                                #   no holiday list gives an "expected" date. Expiry week = 7
                                #   calendar days or fewer (PHYSICAL_SETTLEMENT_DAYS). Owns the
                                #   expiry sentence and the physical settlement reminder used by
                                #   the scan results and the Telegram alert. It is also how the
                                #   alert path reaches that constant: alerts/ may not name the
                                #   sizing module (Gotcha 39)
  short_term.py                 # Legacy single-axis module; only _compute_rsi still used (chart RSI subplot)
  long_term.py, intraday.py     # Legacy single-axis modules — no importers, kept pending review
  zone_engine/                  # Core GTF engine (all zone detection lives here)
    candles.py                  #   Candle classification (boring/exciting/strong)
    patterns.py                 #   Legin-base-legout pattern detection + boundary marking
    scoring.py                  #   ODD trade score + M3 test counting + M8 closing quality
    models.py                   #   Zone dataclass (34 fields, 3-stage layering)
    filters.py                  #   Display filtering (freshness/score/nearest-N)
    trend.py                    #   50 SMA clock method (Stage 2)
    enhancers.py                #   EMA 20 confluence (Stage 2)
    fibonacci.py                #   Fibonacci retracement confluence (Stage 3, opt-in)
  gap_signals.py                # Gap-Up Continuation detector — SINGLE SOURCE shared by the
                                #   Signals page and the research harness (twice-validated rule;
                                #   change thresholds only with a fresh validation run)
  pattern_models.py             # PatternMatch / PatternPoint + to_dict/from_dict
  pattern_scanner.py            # Watchlist orchestration, result filters, export rows
  pattern_detectors/            # Chart-pattern engine — SEPARATE from zone_engine
    pattern_types.py            #   Family and type label constants (single source)
    shared.py                   #   PatternCandidate + candidate_to_match (stage/bias/confidence/R:R).
                                #   NOTE: imports helpers FROM triangles.py — triangles is the de-facto
                                #   base module (frame prep, swing detection live there)
    triangles.py                #   Symmetrical / ascending / descending; also _prepare_frame and
                                #   _find_swings used by every other detector
    vcp.py                      #   Volatility contraction / tight base
    range_breakouts.py          #   Rectangle range + bull/bear breakout
    flag_pennant.py             #   Bull/bear flags and pennants
    double_patterns.py          #   Double top / double bottom
alerts/
  telegram.py                   # Telegram delivery + HTML message formatting (zone alerts carry
                                #   the trade plan, or the reason there is none). For a stock with
                                #   listed options a zone alert also carries an F&O ban line (in
                                #   ban, or "not checked"; nothing when not in ban) and an expiry
                                #   line in expiry week. Neither stops the alert; both are escaped
                                #   ("F&O" is not valid HTML as it stands)
  zone_alert_checker.py         # Scans cached results for zone-proximity matches
  manager.py                    # check_and_trigger_alerts: writes signal rows to the alerts table
                                #   (needs a real stock_id, so index/F&O scans never persist)
  inapp.py                      # DEAD CODE — no importers; UI calls storage.database directly
  monitor_control.py            # flock-based status + start/stop for alert_monitor; app
                                #   starts append to logs/alert_monitor.log (same file as cron)
  gap_alerts.py                 # Gap-Up Continuation Telegram alerts: EOD confirmed-signal
                                #   pass (16:00 IST, session-keyed with 2-session catch-up),
                                #   intraday stop-loss/target touches over gap_registry, and
                                #   authoritative EOD resolutions. Three-source bar chain:
                                #   Yahoo daily -> intraday synthesis -> NSE bhavcopy
alert_monitor.py                # Standalone background monitor (runs outside Streamlit).
                                #   Hardcodes Yahoo + Short-term (1y/1d); duplicates the
                                #   zone-proximity math of zone_alert_checker inline.
                                #   Also hosts the gap-signal passes (alerts/gap_alerts.py).
                                #   Started by cron every 5 min on weekdays (Gotcha 32):
                                #   exits SILENTLY when the lock is held; persists only what
                                #   it owns (history/guards/registry) by re-read + merge —
                                #   never writes back its cycle-start config snapshot; warns
                                #   at start when _NSE_HOLIDAYS lacks the current year; tidies
                                #   zone alert history daily (ZONE_ALERT_RETENTION_DAYS = 10).
                                #   Asks for the F&O ban list at most once per cycle and only
                                #   when the cached one is not current (upgrade=False)
config/
  trading_config.py             # Two-axis model: trading types, strategies, enhancers, timeframes
  preferences.py                # JSON persistence with legacy migration; restored at launch (Gotcha 14).
                                #   Holds trading_money (None = not set, no default) and
                                #   risk_per_trade_pct: private, never logged/exported/sent
  alert_settings.py             # Load/save for the Telegram alert config. Saves are ATOMIC
                                #   (tmp + replace); a failed read retries briefly then returns
                                #   in-memory defaults WITHOUT touching the file (the old reset-
                                #   to-defaults path erased the bot token and disabled alerts).
                                #   Also owns the alert-history clean-up: prune_zone_alert_history
                                #   (pure) + clear_old_zone_alerts (re-read, delete by key, save)
                                #   touch ONLY recognisable zone records — never gap state or
                                #   unknown keys
  credentials.py                # Fernet-encrypted broker credentials (~/.market-lens/credentials.json;
                                #   key sits beside the ciphertext — obfuscation, not protection)
  settings.py                   # App constants, data sources, limits
data/
  manager.py                    # DataSourceManager, timeframe-aware fetching, intraday fallback
  nse_bhavcopy.py               # NSE end-of-day file; backup close for an unfinished bar
  market_indices.py             # 8 NSE/BSE option-enabled index snapshots (NIFTY, BANKNIFTY,
                                #   FINNIFTY, MIDCPNIFTY, NIFTY NEXT 50, FPI 150, SENSEX,
                                #   BANKEX), fetched concurrently. Yahoo history for sparkline/
                                #   20-EMA where covered; live NSE all-indices quote overlays the
                                #   headline level, so no-Yahoo indices degrade to quote-only
                                #   (ema20=None), never a fake EMA. The live NSE quotes come from
                                #   /api/allIndices via the app's own host-resolving session
                                #   (data.nse_indices) with an 8s single-attempt budget — NOT
                                #   jugaad's NSELive, whose hardcoded Host header broke on the
                                #   .com->.in move. Market bias = NIFTY vs 20-EMA.
                                #   NOTE: Yahoo's ^NSMIDCP IS "NIFTY NEXT 50" despite the name —
                                #   do not "fix" that mapping to a midcap index
  global_cues.py                # Pre-open global cues for the dashboard card: fetch (never
                                #   raises) + PURE interpretation quoting the 10y global-influence
                                #   study's hit rates (research_engine/output/global_influence).
                                #   Asia's same-morning OPENS are shown, never their prior closes
                                #   (measured as noise); flags fire only at validated thresholds
  market_heatmap.py             # Heatmap universe: 20 index/sector groups, batched Yahoo quotes,
                                #   setup_label (the ONE tile label, side from setup_row),
                                #   unweighted-basket fallback for patchy sector indices
  nse_indices.py                # Refreshes predefined_watchlists.json from live NSE: writes the
                                #   TRACKED repo file ATOMICALLY, only when a list changed, then
                                #   clears load_predefined_watchlists' lru_cache so open pages see
                                #   new counts without a restart. F&O list from the OFFICIAL
                                #   /api/underlying-information (data.UnderlyingList); OI-spurts is
                                #   fallback only — it lists just traded-OI underlyings and ran 7
                                #   stocks short the day new F&O entrants joined (2026-12-30), so a
                                #   fallback refresh is ADDITIVE ONLY: saved symbols missing from
                                #   the feed are kept and reported (fno_removals_skipped), never
                                #   removed — only the official list removes. A plausibility guard
                                #   (<80% of saved count = failed) stops a truncated response
                                #   wiping the universe. The NSE host is resolved from the
                                #   homepage's final URL (.com 301s to .in)
  nse_lot_sizes.py              # NSE's official F&O market lots (nsearchives .../content/fo/
                                #   fo_mktlots.csv) through the app's own session: lot size per
                                #   symbol PER EXPIRY MONTH. Explicit fetch only; disk cache for
                                #   one IST calendar day (~/.market-lens/lot_sizes, redirectable
                                #   for tests). A blank month or unknown symbol is None, never
                                #   filled from another month
  nse_fno_ban.py                # NSE's "securities in ban period" list (nsearchives
                                #   .../content/fo/fo_secban.csv, dated copies under
                                #   /archives/fo/sec_ban/). THREE answers only: IN_BAN, NOT_IN_BAN,
                                #   NOT_CHECKED; anything short of a valid list for the right date
                                #   is NOT_CHECKED. The list applies to the trade date the FILE
                                #   names. current_ban_list() reads the disk cache (pages, no
                                #   network); refresh_ban_list() is the only fetch (scan, "Load
                                #   options", monitor). Never raises, 12s budget, cache in
                                #   ~/.market-lens/fno_ban (redirectable). Never written to an
                                #   analysis result or the saved scan. See Gotcha 39
  nse_options.py                # Live NSE option chain via the app's own host-resolving session
                                #   (data.nse_indices, NOT jugaad's broken NSELive) — EXPLICIT
                                #   fetch only, 20s thread budget / 8s per request, IV==0 treated
                                #   as missing, never raises. /api/option-chain-contract-info
                                #   lists expiries; /api/option-chain-v3 serves ONE expiry per
                                #   request, so the wrapper fetches each listed expiry and merges
                                #   — a single call LOOKS complete but far months are empty
  earnings_calendar.py          # Results calendar, disk-cached daily (~/.market-lens/earnings)
  sources/base.py               # DataSource ABC + drop_incomplete_bars() + fill_missing_sessions()
  sources/yahoo_finance.py      # Working source; unadjusted prices (auto_adjust=False)
  sources/jugaad.py             # Working source for HISTORY (NSE direct, UTC->IST dates, 30s
                                #   timeout); its live fetch_quote fails fast — no working NSE
                                #   per-equity quote endpoint found as of 2026-12-31
                                #   (none found; getSymbolData not ruled out)
  stock_list.json               # 2,374 NSE stocks
  predefined_watchlists.json    # NIFTY50, BANKNIFTY, F&O index watchlists
ui/
  components/panels.py          # Shared surfaces: stat_card, filter_chip, kv_row,
                                #   page_title, panel_head, bias_pill, ban_tag (the red "BAN"
                                #   tag, date on hover),
                                #   scan_progress (5 styles), page_slice/pagination_bar, SVG icons.
                                #   Pagination keeps {key}_size / {key}_page as PLAIN session
                                #   values and uses callbacks, never st.rerun() (Gotcha 29)
  components/stock_detail.py    # Chart page: 7 tabs + Setup Summary / Trade Plan rail. Trade-plan
                                #   lines have a toggle and are never drawn on a ?sig=gapup chart.
                                #   The header badge is filled AFTER the chart panel, from the
                                #   interval's own result, so it agrees with the Trade Plan panel.
                                #   Each Trade Plan panel leaves an EMPTY "Position Size" row that
                                #   is filled after the Trade Plan tab has sized the option
  components/option_sizing.py   # Options Position Size section under the plan on the Trade Plan
                                #   tab. A stock in the F&O ban gets a red warning ABOVE the size
                                #   (the size and the lots are unchanged); "not checked" is a
                                #   caption. "Load options" button (the only fetch), expiry/strike
                                #   pickers, the size, the estimated loss at the stop loss, the
                                #   estimated result at Target 1 (losses in the warning colour),
                                #   the break-even at expiry and the notes. Picks and the chain
                                #   live in the plain session value optsize_state (Gotcha 29),
                                #   dropped when another stock is opened. Ends with "Add to journal"
  components/journal_add.py     # "Add to journal" form under the options size, once a contract
                                #   is chosen: prefilled from the plan and the size, the user types
                                #   the price paid, lots, date, a Practice switch and a note. A cost
                                #   over the limit is warned about, saved and marked. One form = one
                                #   token = one save (callback guard + UNIQUE save_token). No
                                #   logging, no st.rerun(). State: plain session value
                                #   journal_add_state, started again for another contract
  components/stock_card.py      # build_detail_url() deep-link builder (live).
                                #   render_stock_card grid is UNREACHABLE — see Gotcha 22
  components/sidebar.py         # Two-axis control panel, market status, watchlist picker,
                                #   primary/secondary nav, NSE index refresh
  components/watchlist_panel.py # Watchlist Manager page body: CRUD, autocomplete add,
                                #   own price path (session cache + yfinance direct fallback)
  components/tradingview_chart.py # NOT an embed — placeholder box + tradingview.com deep link
                                #   (free tv.js widget won't load NSE data reliably)
  components/alerts_toggle.py   # DEAD CODE — no caller; alerts_on flag is live but has no
                                #   sidebar UI to set it
  pages/dashboard.py            # Scan engine (run_scan, scan_context) + shared helpers.
                                #   NOT a page — see Gotcha 22. run_scan asks for the F&O ban
                                #   list (refresh_ban_list) and writes nothing about it to results
  pages/market_overview.py      # Dashboard landing page (global cues card, option-index
                                #   overview, scan overview, heatmap widget, movers, top
                                #   opportunities, quick tools). Best Long / Best Short / Top
                                #   Opportunities rank by Action, ODD, Target 1 not blocked,
                                #   nearness to the entry (% of price), then symbol. A stock in
                                #   the F&O ban gets a BAN tag there; the ranking is unchanged.
                                #   Five panels are preference-gated (Settings > Dashboard
                                #   Content); disabled panels fetch NOTHING (movers build no
                                #   quote universe, a hidden cues card makes no Yahoo batch), and
                                #   Market Bias falls back to a NIFTY-only fetch when the index
                                #   panel is off. All-NSE movers default OFF (full-universe quote)
  pages/market_heatmap.py       # Full heatmap page: group grid + per-group stock tiles,
                                #   st.cache_data quotes (15min groups / 5min stocks),
                                #   scan-setup overlay applied OUTSIDE the cache
  pages/analysis_results.py     # Scan results: cards, filters, ranked table (with Entry, Stop
                                #   Loss, Target 1; RR (Min) = room to opposing zone), View links.
                                #   One zone per row: every zone column comes from setup_row;
                                #   executes the scan and saves the latest_analysis_snapshot.
                                #   Above the table: one line on the F&O ban (how many scanned
                                #   stocks, which date, or "not checked") and, in expiry week,
                                #   ONE notice. A BAN tag sits beside the Action. All looked up
                                #   when drawn, never read from the scan
  pages/alerts_page.py          # Zone-proximity matches + Telegram alert history.
                                #   "Clear past alerts" (confirm step) permanently deletes zone
                                #   alert records from before today via clear_old_zone_alerts;
                                #   today's cooldown keys and all gap state always survive. With
                                #   cooldown "once per zone" a deleted record lets that zone
                                #   alert again (the confirm text says so when active)
  pages/reports_page.py         # F&O results monitor (earnings calendar, timing filters)
  pages/settings.py             # Status strip, dashboard-content panel (5 persisted
                                #   visibility toggles), Position Sizing panel (trading money,
                                #   risk per trade, the rupee limit), chart/alert/appearance panels,
                                #   Telegram setup, monitor control, data management
  pages/pattern_scanner.py      # Pattern scan setup (family, type, scope, filters)
  pages/pattern_results.py      # Pattern results table + scan execution
  pages/pattern_detail.py       # Single-pattern chart with trendline overlays
  pages/pattern_common.py       # Universe resolution + pattern deep-link builder
  pages/trade_journal.py        # Trade Journal page (bought stock options): real/practice switch
                                #   (real by default, never mixed), summary of closed trades with
                                #   results by exit reason / buy or sell plan / ODD score, open
                                #   trades with days to expiry and a caution inside 7 days, close /
                                #   edit / delete (confirm step) / add by hand, CSV download with a
                                #   money-figures note. Fetches NO prices. Every button acts through
                                #   a callback and the outcome is shown at page level (Gotchas 29,
                                #   30). No logging. Replaced placeholders.py, which is deleted.
                                #   The close form starts with price and reason EMPTY and is
                                #   refused until both are filled in (a typed 0 is allowed)
  pages/research_page.py        # Market Lens Research Engine (Findings, Trade Candidates,
                                #   Run Research placeholder, Engine Config, Validation History).
                                #   Reads ONLY research_engine.store/importer — never harness
  pages/options_trade_lab.py    # Options Trade Lab (Research Engine sub-page): researches ONE
                                #   bought CE/PE idea — stock setup (point-in-time, frame cut at
                                #   the research/buy date) and option suitability judged
                                #   separately. All interpretation in research_engine/trade_lab.py
                                #   (pure, tested); live NSE chain via data/nse_options.py behind
                                #   an explicit fetch button. Premium Burden (not cheap/expensive),
                                #   observed-flags-only scores + data-coverage meter, three-badge
                                #   expiry model (Confirmed by NSE / Unverified suggestion / Manual)
  pages/gap_signals.py          # Signals page: rules graduated from the Research Engine.
                                #   Gap-Up Continuation (daily, long, confirmed EOD only) with a
                                #   lifecycle tracker: signals from the last 60 sessions walked
                                #   under the exact backtest rules into Active / Target hit /
                                #   Stop loss hit / Time-stopped tabs (counts in labels).
                                #   Detection + tracking live in analysis/gap_signals.py
research_engine/
  harness/                      # Offline backtesting (fetch → detect → simulate → aggregate →
                                #   reports). Carries a BACKTEST-ONLY zone-engine patch behind
                                #   enable_backtest_mode() — see Gotcha 34. CLI-run, not app-run
  store.py                      # SEPARATE SQLite DB: ~/.market-lens/research_engine.db
  importer.py                   # Loads harness outputs into the store as runs (file reads only)
  trade_lab.py                  # Options Trade Lab pure logic: smart-text parser, expiry rules,
                                #   option maths, Premium Burden, sideways/trap scores (observed
                                #   flags only), verdict mapping, intrinsic/time-value split.
                                #   Read-only detect_zones; no harness imports
  cache/, output/               # Generated data — gitignored, never committed
storage/database.py             # SQLite CRUD (9 tables, incl. pattern_scans, gap_scans, the
                                #   single-row latest_analysis_snapshot and journal_trades).
                                #   journal_trades has NO foreign key (deleting a watchlist must
                                #   never delete a trade), is created by init_db on an existing
                                #   database without touching other tables, and its functions do
                                #   not log (Gotcha 38)
utils/
  helpers.py                    # Currency formatting (format_inr = Indian grouping, for money
                                #   amounts), stock list loading, company names
  export.py                     # Excel + PDF export. Zone columns come from setup_row. PDF only:
                                #   the rupee sign is written "Rs." (Helvetica has no glyph) and
                                #   every outside string goes through _pdf_markup before it is
                                #   put in Paragraph markup ("M&M" printed as "M&M;" otherwise)
  market_hours.py               # NSE market hours, holidays (2024-2027, fetched from NSE's
                                #   holiday-master API 2026-12-31), countdown.
                                #   has_holidays_for_year feeds the monitor's staleness warning.
                                #   Also next_trading_day, is_after_close and the ONE copy of
                                #   last_tuesday_of_month (the research engine re-uses it)
  system_info.py                # App-dir disk footprint + cache clearing
  logger.py                     # File + console logging
watchlist/manager.py            # Business-rule layer over DB (limits, uniqueness)
watchlist/models.py             # Watchlist & Stock dataclasses
tests/                          # 39 test files, 878 tests (+ pdf_reader.py, a stdlib
                                #   PDF text reader the export tests share, and conftest.py,
                                #   which keeps EVERY test off NSE's ban list and out of the
                                #   real ban-list and lot-size caches)
```

## Running Locally

```bash
cd /home/gongati/projects/market-lens
source venv/bin/activate
streamlit run app.py
```

## Running Tests

```bash
cd /home/gongati/projects/market-lens
source venv/bin/activate
python -m pytest tests/ -v
```

## Coding Conventions

- **Naming:** `snake_case` for functions/variables, `PascalCase` for classes/TypedDicts. Private helpers prefixed with `_`. Constants are `_UPPER_SNAKE_CASE` (module-private).
- **GTF rule comments:** Each rule implementation is tagged with its M-number in a `# Rule:` or `# M<N>:` comment at the definition site. When in doubt, search for `M<N>` to find where a rule is implemented.
- **Dataclass immutability:** Zone enrichment uses `dataclasses.replace()` to produce new instances rather than mutating fields.
- **Stage separation:** Stage 1 (detection/scoring) fields are never modified by Stage 2 (trend/EMA20) or Stage 3 (Fibonacci). `odd_score` is sacrosanct.
- **Test patterns:** Hand-crafted OHLC DataFrames with inline arithmetic comments explaining body_pct, gap sizes, and threshold hits. Each test isolates one rule or one aspect. Both demand and supply sides are tested. Boundary values are explicitly covered (exactly-at-threshold, one-above, one-below).
- **Legacy compatibility:** Zone dicts carry both new fields (`proximal`, `distal`, `odd_score`) and legacy aliases (`top`, `bottom`, `mid`, `touches`) — see `demand_supply.py:_zone_dict()`.
- **HTML in Streamlit:** `st.markdown(unsafe_allow_html=True)` for custom card layouts. Symbols are HTML-escaped (`html.escape()`) and URL-encoded (`urllib.parse.urlencode()`) for special characters like `&` in M&M.

## Implemented GTF Rules (all passing tests)

| Rule | What It Does |
|------|-------------|
| M2   | Auto-exceptional distal when leg wick exceeds base wick |
| M3   | Zone test counting: wick-entry + close-exit cycles + persistent habitation (4 closes inside = dead) |
| M5   | Exciting candle: body >= 50% of range AND body >= 1.3% of price |
| M8   | Closing concept: legout closes beyond opposing zone? strong/weak/unchecked |
| M10  | Garbage-area rejection: achievement ratio < 0.5 rejects, 0.5-1.0 flags "Weak Departure" |
| M12  | Base width as % of proximal; flags "Wide Base" above 3% (suppressed for missing-base zones) |
| M13  | Proximal marking: WTW vs BTW via priority chain (P1 explosive, P2 doji, P3 ratio) |
| M17  | Missing-base zones: instant reversal, 0 base candles |
| M28  | Time-at-base scoring: 0-3 candles = 2pts, 4-5 = 1pt, 6+ = 0pts |
| M46  | Wick-based invalidation: any penetration past distal (wick or close) invalidates |

**Phase 1 is COMPLETE** (`v0.6.0`, 2026-08-02). Every rule above is implemented and tested.

## Chart Pattern Scanner

A second, independent scanner covering conventional chart patterns. Five families, each a module under `analysis/pattern_detectors/`:

| Family | Types |
|--------|-------|
| Triangle Patterns | Symmetrical, Ascending, Descending |
| VCP / Tight Base | VCP / Tight Base |
| Range Breakouts | Rectangle Range, Bullish Breakout, Bearish Breakdown |
| Flag / Pennant | Bull/Bear Flag, Bull/Bear Pennant |
| Double Top / Bottom | Double Bottom, Double Top |

Every label lives in `pattern_detectors/pattern_types.py` — the single source. Do not re-declare family or type strings in the UI or the orchestrator; they are compared by equality all over the filter chain, and a second copy drifts silently.

Design rules that must hold:

- **It is not part of the zone engine.** `PatternMatch` is its own dataclass, not a `Zone`. Zone output enters only as `zone_context` (nearest demand/supply proximity) and nothing in this pipeline may write back to a zone or to `odd_score`.
- **The forming candle is dropped**, the same as `demand_supply.py` does — `triangles.py` via `_drop_incomplete_latest_bar`, `vcp.py` and `range_breakouts.py` via `df.iloc[:-1]`. Breakout stage is decided against a closed bar, or it flips intraday and reverts by the close.
- **Stage is a three-way**: `Forming` → `Near Apex` → `Breakout Confirmed`. `Breakout Confirmed` covers breaks in BOTH directions; read `breakout_bias` for which way.
- **`_LOOKBACK` is a bar count, not a duration.** 120 bars is ~6 months daily but only ~5 sessions on 15m, so the pattern window shrinks in wall-clock time as the timeframe gets finer.

Results are cached in the `pattern_scans` table so a Pattern Detail deep link can restore them in a new tab (see Gotcha 13 — a new tab is a separate session, and pattern results live in session state).

Two facts a reader of the module list would get wrong:

- **`triangles.py` is the de-facto base module, not `shared.py`.** Frame prep (`_prepare_frame`, forming-bar drop) and swing detection (`_find_swings`) live in `triangles.py` and every other detector imports them from there; `shared.py` itself imports five private helpers *from* `triangles.py`. `shared.py` owns `PatternCandidate` and `candidate_to_match` (stage/bias/confidence/R:R assembly).
- **`apex_proximity` means two different things by family.** For triangles it is percent of TIME remaining to the apex (`Near Apex` at <= 15); for every other family it is percent PRICE distance to the trigger (`Near Apex` at <= 3.0). Both land in the same field and the same sort key, and the export labels the column "Trigger Distance %". Comparing values across families is meaningless.
- **Only the single highest-confidence match per symbol survives a scan** (`run_pattern_scan` keeps `max(candidates, key=confidence_score)`). A stock with both a triangle and a flag reports one pattern.

## Market Heatmap (2026-08-09..08-10, `736fca8` + `1eaf15c`)

A market/sector heatmap dashboard: 20 index/sector groups (`data/market_heatmap.py:GROUPS`) drawn as a clickable tile grid on its own page, with a compact widget on the Market Overview. Not in the sidebar nav — reached from the dashboard's "View Full Heatmap" button, the Quick Tools grid, or a `?heatmap_group=` URL.

- **Tiles are real URL navigations** (`<a target='_self'>` to `?heatmap_group=<id>&heatmap_view=Group Stocks`), which can start a FRESH Streamlit session. Three restore mechanisms make that survivable: `init_session_state()` seeds 11 keys from saved preferences; an empty `analysis_results` is restored from the single-row `latest_analysis_snapshot` SQLite table (written by the results page after each scan); and the heatmap query-param handler uses an idempotency tuple `_hm_qp_last = (group, view)` — not a one-shot flag — so tile-to-tile navigation re-fires but a plain rerun does not clobber in-page selections.
- **Quotes and scan overlays are cached separately.** Group tiles use `@st.cache_data(ttl=900)`, stock tiles `ttl=90` (plus a cache-version salt so a deploy busts already-cached quotes); the scan-setup counts are layered on AFTER the cache (`_overlay_setup_counts`), so a fresh scan updates setups without invalidating quotes.
- **Quotes are repaired, not trusted.** Yahoo's current-session daily row can carry `Close=NaN` for the whole market in the evening (Gotcha 16); such quotes are completed from Yahoo intraday against the last valid close, or marked unavailable — never computed from two old sessions (that is how a stock that fell showed as a top gainer). Displayed top movers are additionally revalidated through `_repair_yahoo_quotes` via Yahoo's fast quote — NSE does not carry this: no working NSE per-equity quote endpoint was found as of 2026-12-31 (none found; getSymbolData not ruled out — /api/quote-equity edge-blocked 403, /api/equity-stockIndices gone, /api/chart-databyindex empty, while index/chain endpoints work), so the old NSE-first attempt and its circuit breaker were retired. On a whole-market NaN-close evening the missing closes are completed in ONE batched intraday download (5m, with a 15m retry for whatever the first batch missed) and logged as a single summary line — the per-symbol loop cost ~14s per refresh on such evenings.
- **Sector tiles can be a basket average, not the index.** When Yahoo's index ticker is missing/not-ok, the tile falls back to an unweighted mean of up to 60 constituents' `change_pct` (`source="basket"` is the only signal). NIFTY200/NIFTY500 tiles are backed by the F&O watchlist by design (`note="F&O coverage"`). Note the division of labour with `market_indices.py`: sector indices live ONLY in `market_heatmap.py` (which papers over Yahoo gaps with the basket), while `market_indices.py` covers only option-enabled index underlyings and papers over Yahoo gaps with a live NSE quote instead — same problem, two different fallbacks.

## Dropped Rules

- **M65/M66** — LOTL merge + achievement weighting. Dropped by directive after an implementation was reverted for corrupting zone markings. Merging widens a zone to the union of its members, which moves the proximal — the entry level being traded. Overlapping zones stay separate. See Gotcha 7.

## Reversed Directives

- **M69 — conventional chart patterns.** Previously marked Do Not Build. Reversed 2026-08-06 and shipped as the Chart Pattern Scanner above. It was excluded on the grounds that it would dilute the GTF zone methodology; it is built as a wholly separate pipeline for exactly that reason, so the zone engine is unchanged. **M57/M58 (candlestick pattern detectors) remain DNB** — that directive was not reversed.

## Next Pending Rules

Phase 1 is complete. In Phase 2, M1 (entry/stop loss/targets) and M7 (ATR buffer) are done in `analysis/trade_plan.py`; M29's Type 2/3 entry mechanics and M50 remain. In Phase 6, M31 position sizing is done for BOUGHT STOCK OPTIONS only (`analysis/position_size.py`); sizing for shares, selling options and multi-leg positions are not built. The trade journal for bought stock options is built (`analysis/trade_journal.py`, Gotcha 38); live profit on open trades, partial exits and broker import are not. F&O ban and expiry-week warnings are built (`data/nse_fno_ban.py`, `analysis/expiry_week.py`, Gotcha 39); market-wide position limit percentages and "close to ban" lists are not.

See `docs/requirements.md` for the cross-checked GTF roadmap (Phases 1-8) and `docs/REFINEMENT_PLAN.md` for the prioritized implementation plan.

After completing any task from `docs/requirements.md`, update both `docs/requirements.md` (mark item DONE with commit hash) and `docs/REFINEMENT_PLAN.md` (update current status). Commit doc changes separately from code changes.

## Gotchas & Non-Obvious Design Decisions

1. **Today's candle drop:** During market hours (before 4 PM IST), `demand_supply.py` drops the last candle from zone detection (`zone_data = data.iloc[:-1]`) because its OHLC values are still changing. The live price is still used for display. This can cause different zone counts/scores depending on when analysis runs.

2. **Extended legout run:** `_extend_run()` walks forward from legout_start while candles are exciting+same direction, up to 6 candles. The `test_scan_start_idx` is `legout_end + 1` (the LAST candle of the extended run + 1), NOT `legout_idx + 1`. Getting this wrong breaks test counting.

3. **M3 "perpetual zone":** If price enters a zone and never leaves (e.g., 16+ candles with High >= proximal), the test count is 0 — because M3 requires a complete enter+exit cycle. The zone stays "fresh" despite price living inside it. Note: entry is wick-based but exit is close-based — a candle must CLOSE outside the zone to complete a test. A candle that enters AND closes outside on the same bar counts as one complete test (same-bar enter+exit).

4. **M46 strict inequality:** Wick or close exactly AT the distal means the zone survives. Any penetration strictly BEYOND the distal (wick or close) invalidates. This is intentional — the zone boundary is the decision point, not the invalidation point.

5. **Legout trimming:** After extending the legout run, any candle that opens outside the zone and touches back in is treated as a test (not a legout continuation). This uses the WTW proximal for the check (widest zone boundary).

6. **Gap-as-legout:** A gap >= 1.3% between consecutive base candles terminates the base and counts as a legout departure. The gap candle can be boring — the gap itself is the institutional conviction signal.

7. **`_merge_overlapping_zones()` exists but is DELIBERATELY not called** from `filter_zones()`. The merge-intervals code is present in `filters.py`, and wiring it up is M65 — which was implemented once, corrupted the zone markings on real charts, and was reverted and then dropped by directive. This is not dead code awaiting completion: merging widens a zone to the union of its members, which moves the proximal, and the proximal is the entry level being traded. Overlapping zones stay separate, each reflecting its own base candles only. Do not "finish" it.

8. **Data source limitation:** Yahoo Finance and Jugaad Data (NSE) both work. The other 4 sources (NSE India, Zerodha, Upstox, TradingView) are scaffolded but require credentials or unavailable libraries.

9. **Yahoo silently drops trading days.** For some symbols Yahoo omits an entire session — e.g. Mon 2026-07-27 is missing for TORNTPHARM, RELIANCE and LUPIN but present for TCS, INFY, SBIN, ITC and ONGC. A gap is indistinguishable from a shorter dataframe, so nothing can detect it. Jugaad reads NSE directly and has the day. A missing candle shifts base counts and legout runs, so zone output can differ between sources for reasons that are not a bug in the engine.

10. **Prices are UNADJUSTED (`auto_adjust=False`).** Yahoo defaults to dividend-adjusted history, which shifts every pre-dividend candle down by the dividend and so misplaces zones against the current price. Both `yahoo_finance.py` and `manager._default_fetch_fn` pass `auto_adjust=False` so levels match TradingView, TraderTiger and Zerodha Kite. Keep the two in step — they are separate code paths.

11. **The detail chart fetches its own bars.** `render_stock_detail` calls `fetch_by_interval` for the selected candle interval; no OHLCV frame is passed in. A prefetch-and-prime path used to exist but its cache key could never match the interval cache's, and the two paths fetch different windows anyway (dashboard uses the trading type's timeframe, 1y for Options Trading; the chart uses the interval's, 5y for Daily). Do not "repair" that by aligning keys — it would show a different history on first render than on later ones.

12. **Chart caches are keyed by data source.** `detail_cache_{symbol}_{interval}_{use_fib}_{source}`. Without the source component, switching Yahoo -> Jugaad hits the cache and replays the old source's bars, and the source-aware fetch never runs.

13. **A new browser tab is a separate Streamlit session.** The "View" deep link (`?stock=...`) carries the analysis context — `src`, `tt`, `ps`, `enh`, `cf` — because the new tab cannot see the opening tab's session state. `app.main()` validates each against its allowed list before applying, and must do so BEFORE `render_sidebar()`. Anything that changes what the chart draws belongs here: `cf` (zone confirmation) was missed at first, and every chart opened from the dashboard silently rendered with the mode off, which looked like the drawing code was broken. `cf` also seeds `sidebar_screener_confirmation`, or the new tab's checkbox renders unticked while the mode is active.

14. **Preferences ARE restored at launch (reversed in `1eaf15c`, 2026-08-10).** This gotcha used to say the opposite. `init_session_state()` now seeds eleven session keys from `user_preferences.json` — watchlist selection (`selected_watchlist_id`, `watchlist_source`, `selected_predefined_watchlist`, `selected_nse_batch`), the two-axis triple (`trading_type`, `primary_strategy`, `enhancers`), `selected_data_source`, `alerts_on`, plus `show_candle_tooltip` and `last_analysis_timestamp`. The change was forced by the heatmap: tile clicks are real URL navigations that can start a fresh session, and the watchlist selection has to survive them. The Settings page still labels the block "Last Used Selections" — that label is now stale.

15. **A bar with a missing OHLC value is silently corrupting, not merely undrawable.** Every comparison against NaN is False, so `classify_candle` reports a NaN-close bar as a BORING DOJI — a plausible base candle that can extend a base, shift `base_end_idx` or break a leg-out run, with nothing raising anywhere. `drop_incomplete_bars` in `sources/base.py` removes such rows in both working sources. Volume is deliberately NOT checked: a zero-volume session is a real if illiquid bar.

16. **Yahoo leaves the daily close unset for the WHOLE market, not one symbol.** On 2026-07-31 every stock checked came back with open, high, low and volume but `Close=NaN`. Treating this as a per-symbol quirk led to a guard that stripped the latest bar from every chart at once. When the last bar looks broken, check a second symbol before concluding it is specific to one.

17. **The missing close is repaired from Yahoo INTRADAY first, NSE bhavcopy second.** Authority is not the only axis: the bhavcopy costs ~5s and NSE rate-limits, while intraday costs ~200ms, comes from the same provider as the bar being repaired, and was verified to return NSE's exact close. Bhavcopy-first made every chart open stall for seconds and sometimes paid that cost only to fail. Bhavcopy remains the backup because Yahoo keeps only ~60 days of hourly data, so an older session genuinely needs NSE. Repair runs BEFORE the drop, and only on the last bar of daily data — a gap mid-history is a different problem.

18. **`nse_bhavcopy` caches to `~/.market-lens/bhavcopy` and retries failures.** A success is cached permanently (the file cannot change once published); a failure backs off for 120s rather than being cached forever, because caching one transient NSE response left no symbol repairable for the whole process. NSE also changed the schema — `TckrSymb`/`OpnPric`/`ClsPric` now, `SYMBOL`/`OPEN`/`CLOSE` in older archives — and both are parsed, since wrong column names fail SILENTLY. Only the `EQ` series is kept; BE and BZ rows share the same ticker.

19. **Tests that touch the bhavcopy must redirect `_DISK_CACHE`.** `tests/test_incomplete_bars.py` has an autouse fixture pointing every cache at `tmp_path`. Without it a test fixture is written into the REAL cache under `~/.market-lens`, where the app reads it back as a genuine session — observed serving a fabricated RELIANCE close of 1510.00 against an actual 1307.80.

20. **Streamlit renders `react-aria-ComboBox`, not BaseWeb.** Sidebar CSS in `app.py` hooked on `[data-baseweb="select"]` matched NOTHING — there are zero BaseWeb elements in this build's DOM — so the rule sat there looking correct while doing nothing. Selectbox styling must target `.react-aria-ComboBox`. Related: the select control already HAS a 1px border, coloured white; on the white section cards that reads as no border at all, so only the colour needs changing, never the box. Verify UI selectors against the running app (`javascript_tool` + `getComputedStyle`) rather than by inspection — a wrong selector fails silently and looks identical to a wrong value.

21. **Popover content renders in a portal OUTSIDE the sidebar.** `st.popover` bodies land under `[data-testid="stPopoverBody"]` at body level, so `section[data-testid="stSidebar"] ...` rules do not reach the screener's dropdowns even though they appear inside the sidebar visually.

22. **`dashboard.py` is not a page.** It holds the scan (`run_scan`, `scan_context`) and the helpers the pages share — the screener predicate, exports, the per-stock detail view, single-stock analysis for deep links. `app.main()` routes fifteen states on `st.session_state.active_page`: `dashboard` → `market_overview.render_market_overview` (the `else` fallthrough — any unknown value lands here), plus `analysis_results`, `stock_detail`, `market_heatmap`, `alerts`, `reports`, `trade_journal`, `watchlist_manager`, `settings`, `research`, `signals`, `options_trade_lab`, `pattern_scanner`, `pattern_results`, `pattern_detail`. `_render_filter_sort_bar` and `_render_results_grid` are still in `dashboard.py` but UNREACHABLE — they lost their caller in the page split and are kept pending review, not because anything calls them. That orphaning also strands `render_stock_card` in `stock_card.py` (only `build_detail_url` is still live from that module).

23. **Every helper in `panels.py` must emit newline-free HTML.** A multi-line f-string produced a whitespace-only line whenever an optional slot (the icon) was empty, and a blank line TERMINATES a markdown HTML block — everything indented after it was then parsed as an indented code block, so cards without an icon rendered their own source as visible text. Cards with icons rendered fine, which is why it survived review.

24. **Never make Streamlit's toolbar `position: fixed` without pinning its size.** Streamlit styles `[data-testid="stToolbar"]` at `width/height: 100%`; going fixed resolves those against the VIEWPORT, turning it into a full-screen invisible sheet at `z-index: 1000` that swallows every click and scroll. Geometry is pinned to `auto` and `pointer-events` is `none` on the container with `auto` only on its children. After any change adding `position: fixed` or `z-index`, probe `document.elementFromPoint` at several page coordinates — a visibility check is not a usability check.

25. **`st.tabs` cannot preselect a tab** — whatever is listed first is what opens. The chart page lists Chart first for that reason, even though the design puts Overview first.

26. **`get_all_alerts()` / `get_unread_alerts()` return DICTS, not objects.** `getattr(row, "message", None) or str(row)` therefore always misses and falls through to printing the entire row — id, stock_id, is_read and all — as the alert text. Invisible until an alert exists.

27. **Result-calendar fetches must pass `cache_only=True` on render.** `earnings_calendar.get_earnings` fetches anything uncached, which on page open is 39s for Nifty 50 and ~164s for the 208-stock F&O universe. Fetching is an explicit user action (the Refresh button), never a side effect of navigation. As with the bhavcopy cache, `_DISK_CACHE` is module-level so tests can redirect it — a fixture written into the real cache is served back as a genuine result date.

28. **Worktree branch warning:** This repo uses worktrees. Always commit to named feature branches (e.g., `feature/demand-supply-refinement`), never to `claude/wizardly-*` worktree branches. Never stage the `.claude/` directory. Git commands must use WSL bash: `wsl -d Ubuntu -- bash -lc "cd /home/gongati/projects/market-lens && ..."`. Commit messages containing apostrophes break BOTH layers: the heredoc alone is not enough, because `wsl -- bash -c '...'` is itself single-quoted and an apostrophe inside terminates it, silently truncating the message at that word. Write the message to a file and use `git commit -F <file>`.

29. **Streamlit DISCARDS the state of any widget not instantiated during a run.** A button that calls `st.rerun()` ends the script; every widget below it is never created, so its state is garbage-collected and the next run starts it from its default. On the Reports page the refresh buttons render above the `Only F&O` toggle, so pressing Refresh silently reset the universe from 208 stocks back to the default watchlist — it looked like the refresh was rewriting the selection. Two defences, both in use: instantiate the toggles BEFORE the buttons even when they appear below them (create the column rows up front and write into them out of order), and do not call `st.rerun()` at all when the page re-reads its data further down the same run. `_seed_result_filters` in `pattern_results.py` shows the third option — `setdefault` every key on every run, which self-heals. The shared pagination bar hit the same trap twice over: its page buttons called `st.rerun()` above the rows-per-page selector, so choosing 100 rows and pressing the next arrow showed rows 21-40 at the default size. It now uses the fourth option: buttons and selector act through `on_click` / `on_change` callbacks (which run before the script, so nothing ends a run early), and the chosen size lives in a plain session key that the selector only reports into, so it also survives visiting another page.

30. **`st.empty()` inherits the width of whatever container is open when it is CREATED**, not where its content ends up. `_refresh()` was called from inside `with c1:`, one third of the header's right-hand column, so the standalone progress card — built for `min(720px, 100%)` — laid out in a 117px strip and wrapped every word to one character per line. Buttons inside columns must only RECORD a request; the page body performs it. Measured after the move: 117px → 1130px container, card at its intended 720px.

31. **A sort key that groups before it orders makes correct data look missing.** The alerts feed keyed "Latest first" on `(origin == "Sent", time)`, so every live scan match outranked every delivered alert whatever the timestamps said. New Telegram alerts were on disk, parsed and deduped correctly, and still could not reach the top of a list named "Latest first" — the Refresh button got blamed twice. Sort on the quantity the label promises; rows missing that quantity go last, not first and not as zero.

32. **Monitor status is probed with flock, never the PID in the lock file.** The PID is still there, and still parses, long after the process it names has died — a stale lock file would report a crashed monitor as running forever. `alerts/monitor_control.py` tries to TAKE the lock: if that succeeds nobody held it, so nothing is running, and it releases immediately (holding it even briefly would make the Start button beside it believe a duplicate exists). The PID is read only after the lock is shown to be held, and only to signal. Related: the cron entry is `*/5 * * * 1-5` with the same command — every 5 minutes on weekdays, relying on the single-instance lock, because the old once-a-day `45 3 * * 1-5` slot silently skipped any day WSL was not up at 03:45 (alerts went out on only ~15 of 80 trading days). The monitor therefore exits SILENTLY when the lock is already held — one log line per denied cron attempt would be ~190 lines of noise a day.

33. **The Research Engine harness patches the zone engine — behind an explicit switch, quarantined to harness runners.** `detect_zones` deliberately discards zones whose FUTURE price action invalidates them (M46 forward scan). Correct live; fatal in a backtest (only zones whose stops were never hit survive — an early research run showed literally zero losing zone trades). `research_engine/harness/detectors.py` therefore patches `score_zone` via `enable_backtest_mode()`, which ONLY harness CLI runners call; the harness zone detectors raise if it hasn't been called, and `disable_backtest_mode()` restores the engine. Nothing in `ui/`, `analysis/` or app paths may call it — `tests/test_research_engine.py` enforces this (importing the Research page must leave `score_zone` untouched).

34. **The Research Engine is architecturally separate, including its storage.** Its SQLite lives at `~/.market-lens/research_engine.db` (never in `market_lens.db`); `ui/pages/research_page.py` reads ONLY `research_engine.store`/`importer` (file/DB readers) and must never import `research_engine.harness`. The sidebar item "Research ↗" is an `<a target="_blank">` to `?research=1` (native buttons can't open tabs) — a new tab is a separate Streamlit session, which is the point: the dashboard keeps working in the original tab. Trade Candidates there are HISTORICAL backtest decisions with outcomes, labelled research classifications (TAKE candidate / WAIT / WATCH / REDUCE SIZE / AVOID / NO TRADE), never buy/sell recommendations, and are not surfaced on the main dashboard until out-of-sample validation passes.

35. **"F&O universe" and "F&O Stocks" are different things on the Reports page.** The first is the `Only F&O` toggle; the second is a predefined watchlist that happens to hold the same 208 symbols. With the toggle off the page falls back to the sidebar watchlist and labels it with that watchlist's own name, so a user whose watchlist is already `F&O Stocks` sees 208 either way and the toggle looks broken. It is not — check which label is showing before debugging. Related: the earnings cache is valid for one CALENDAR DAY, so the first visit each morning legitimately shows an empty table and a prompt to refresh.

36. **A trade plan belongs to the bars it came from.** `build_trade_plan` reads the zones, `current_price` and `atr14` off one analysis result, so call `attach_trade_plan` AFTER the live price is written to that result. Two surfaces can differ without a bug: the scan loads 1y of daily bars and the chart 5y, so the chart may see an older zone (3 of 50 large caps had different levels). `timeframe_text` prints the history for that reason. One zone per stock: the scan table (with its sort, Status/Strength filters and the sidebar screener's score/strength/proximity test), the exports and the chart page's header badge and Setup rail all take their zone from `trade_plan.setup_row`, which is the plan's zone when there is a plan and the highest-scoring zone only when there is none. Never pick `max(zones, key=odd_score)` on a new surface. The dashboard (Best Long / Best Short, Top Opportunities, breadth, the selected-stock card) and the heatmap tile label (`data.market_heatmap.setup_label`, the only copy) read it too. Best Long lists only BUY stocks and Best Short only SELL, so a WAIT stock is never a "best" anything. Only `_zone_state_counts` (near demand / near supply / waiting) is separate on purpose: it counts zones near price, a different question. Alerts fire for zones the plan is not about: always pass the plan through `plan_for_zone`, or a supply alert carries a demand entry. Yahoo prices are 32-bit; compare them to the paisa.

37. **An option's lot size belongs to its expiry MONTH, and the trading money belongs to this machine.** Lot sizes are not in the option chain. They come only from NSE's market-lots file (`data/nse_lot_sizes.py`), which has one column per month because a revision rolls in by expiry: on 2026-12-28 INFY was 400 a lot for the December expiry and 500 for January. Always ask `lot_size_for(table, symbol, expiry)` with the chosen expiry; a blank cell means the stock has no contract that month and is returned as None, never copied from a neighbour. No lot size, no trading money, no trade plan or no usable price each give "no size" with a reason. Zero lots ("too big for your limit") is a real answer and is not one of those. The size is worked out on the Trade Plan tab only and returned to the page: never attach it to an analysis result, because that dict is what the exports, the saved scan and the Telegram alert are built from, and `tests/test_position_size.py` fails if an outward-facing module so much as names the setting. `analysis/position_size.py` and `ui/components/option_sizing.py` do not log at all.

38. **A journal entry is a copy, not a link.** `journal_trades` has no foreign key to `stocks` or `watchlists` on purpose: deleting a watchlist cascades through `stocks` and must never take a trade with it. Every plan number (stock entry, stop loss, targets, zone, ODD score, timeframe, the premium shown, the suggested lots, the loss limit and risk %) is copied into the row when it is saved, so never re-derive one from a later scan or from today's settings — an edit judges `over_limit` against the row's OWN `loss_limit`. No Settings clear button touches the table; `tests/test_trade_journal.py` lists those buttons and fails when a new one appears, so add the new one there. A double click is stopped twice: the save callback acts only while its token is the open form's and unused, and `save_token` is UNIQUE in the table. Practice and real trades are never summed together: go through `of_kind` / `summarise(trades, practice)`, never over the raw list. Money stays on this machine: the three journal modules and the journal functions in `storage/database.py` do not log, nothing in `alerts/`, `alert_monitor.py`, `utils/export.py` or `utils/logger.py` may name the journal, and the only way out is the CSV the user downloads. The columns are called `loss_limit` and `risk_pct` because the position-size privacy test forbids the settings' own names in `storage/database.py`. Two Streamlit traps met here: the page's tab labels are fixed text, because a label carrying a count changes when a trade is closed and `st.tabs` then jumps back to its first tab; and AppTest files an expander that has an icon under `status`, not `expander`.

39. **An F&O ban belongs to ONE trade date, and silence must never read as "not in ban".** NSE's list (`data/nse_fno_ban.py`) is a two-line text file, not a CSV: line 1 is `Securities in Ban For Trade Date 04-JAN-2027:`, then `1,SAIL`; an empty list is `... 17-NOV-2026: NIL` on line 1 alone. NSE replaces it on the evening BEFORE the date it names (17:39 to 23:50 IST over 34 files checked), so a list is current when its date is today's session or, after the close or on a non-trading day, the next trading day. Only a valid list for such a date gives "in ban" or "not in ban"; a missing, old, unreadable or odd file is "not checked" and the pages and the Telegram alert say so. A header with no stock and no `NIL` is a cut-off file, not an empty list. The ban is looked up when a page is drawn or an alert is written and is NEVER stored in an analysis result or the saved scan, so a scan reopened later shows that day's ban. Pages read the disk cache only (`current_ban_list`); the three fetches are the scan, "Load options" and the monitor (once per cycle, only when the cache is not current). After the close the cached list for today still applies but tomorrow's is wanted, so a scan asks again at most every 30 minutes. A stock without listed options shows no ban information at all (`ban_info` returns None; today's lot table decides, else the saved "F&O Stocks" list). The tag and the warning change nothing: not the Action, the order, the filters or the lots. Two traps: `alerts/*.py` and `alert_monitor.py` may not name the sizing module (the privacy test in `tests/test_position_size.py`), so the expiry rule reaches them through `analysis/expiry_week.py`; and `tests/conftest.py` switches the ban-list download off and moves its cache for every test, because a scan, "Load options" and the monitor would otherwise call NSE from tests that are about something else.

## Critical Instruction

**Always check GTF methodology rule definitions (M-numbers) before modifying demand/supply marking logic.** The rules interact in subtle ways (e.g., M2 affects distal, M13 affects proximal independently; M3 test entry is wick-based but exit is close-based, while M46 invalidates on ANY penetration past the distal, wick or close; M8 is a flag that does NOT change ODD score). Read the relevant test cases in `tests/test_zone_engine.py` before changing any detection or scoring code — each rule has dedicated tests that document the exact expected behavior with hand-crafted OHLC data and inline arithmetic.
