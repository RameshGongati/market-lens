# Market Lens — Refinement Plan

Prioritized implementation roadmap derived from the cross-check of the master requirements document against the codebase (2026-07-18). Items are ordered by dependency and phase.

---

## Immediate — Close Phase 1 Gaps

### Resolved

- ~~M3 Prolonged Habitation~~ — Deemed unnecessary (2026-07-20). Enter+exit cycle counting correctly handles all real-world cases (e.g., NHPC consecutive daily tests). No code change needed.
- ~~M3 Same-Bar Enter+Exit~~ — Fixed (`7c96f2c`, 2026-07-20). A candle that enters AND exits the zone on the same bar now counts as one complete test. Entry and exit checks are separate `if` blocks instead of `if/elif`.
- ~~M3 Close-Based Exit~~ — Fixed (`ba9e212`, 2026-07-20). Exit now requires candle to CLOSE outside the zone, not just wick. A wick that enters the zone but closes inside does not count as tested. Discovered via BAJFINANCE RBD zone (Jul 20 candle).
- ~~M3 Persistent Habitation~~ — Added (`144a0bc`, 2026-07-20). If 4 consecutive candles close inside a zone after entry, the zone is invalidated (imbalance exhausted). Counter resets on any close outside. Discovered via ADANIPORTS DBR zone where price sat inside for 14+ candles.
- ~~M46 Distal Wick Breaches~~ — Resolved by changing M46 to wick-based invalidation (`458ba6c`, 2026-07-20). Any wick past distal now destroys the zone, so a "wick breaches" counter is unnecessary.
- ~~M10 Garbage-Area Rejection~~ — Implemented (`44ef8e9`, 2026-07-26). Achievement ratio = legout_move / base_range. Ratio < 0.5 rejects garbage zones; 0.5-1.0 flags "Weak Departure"; >= 1.0 is "Clean". Skipped for missing-base (M17) and near-zero base ranges. Does not modify ODD score. 10 tests added.
- ~~M12 Narrow Base Width~~ — Implemented (`7e0d79d`, 2026-07-27). `base_width_pct = (base_high - base_low) / proximal * 100`, using the full base range regardless of M13's marking. Information only — no filtering, no score change. Flagged "Wide Base" on the chart above 3% (`WIDE_BASE_THRESHOLD_PCT`, public so the UI imports it), with the raw number always shown in a detail-panel expander. Flag suppressed for missing-base zones: their turning-point candle is exciting by definition, so its range sits near the threshold structurally and the warning was misleading. 6 tests added.

- ~~M17 Docstring Fix~~ — Fixed (`559cb9e`, 2026-08-02). The docstring named
  the body bottom of the legout for demand proximal; the code computes
  `min(body_top_tp, body_top_legout)` — the more conservative of the two body
  tops, the edge nearer the distal. For demand the old text pointed at the
  opposite end of the body from what is computed, so anyone reasoning about
  M17 from the docstring had the zone boundary wrong. Docstring only.

### Remaining

**Nothing. Phase 1 is COMPLETE** (2026-08-02, tagged `v0.6.0`). The last
outstanding rule, M65/M66, was dropped by directive — see below.

---

## Phase 1 — Dropped

### M65/M66 — LOTL Merge + Achievement (DROPPED, 2026-08-02)

**Dropped by directive.** Implemented once and reverted: it "completely messed
up the zone markings" on real charts. The branch was reset, so nothing of that
attempt survives in history.

Merging widens a zone to the union of its members, which moves the
**proximal** — and the proximal is the entry level being traded. Overlapping
zones are therefore kept separate, each reflecting its own base candles only.

`_merge_overlapping_zones()` stays in `filters.py:78-108` but is deliberately
**not called** from `filter_zones()` — see Gotcha 7 in `CLAUDE.md`. It is not
dead code awaiting wiring; leave it unwired unless this decision is revisited.

If it ever is revisited: validate merged boundaries against real charts across
many symbols *before* committing, not just against unit tests. Unit tests
cannot tell you a zone edge moved to the wrong price.

---

## Phase 2-8 — Future Phases

Listed in recommended implementation order within each phase. See `requirements.md` for full specs.

### Phase 2: Trade Computation
1. ~~**M7** — Volatility buffer~~ — DONE (2026-12-31)
2. ~~**M1** — Entry/SL/target at 2R~~ — DONE (2026-12-31), see *Trade Plan* below
3. **M29** — Entry Types 1/2/3 mechanical detection. The label is shown; the mechanics are still TODO

### Phase 3: Multi-Timeframe
4. **M18/M23** — 3-TF architecture (major infrastructure)
5. **M19-M21** — Curve/location/trend gating
6. **M22/M27** — HTF priority and execution gate
7. **M25/M26** — Score-then-context tie-breaking
8. **M50** — Refine wide HTF zone via LTF (depends on 3-TF)
9. **M34-M39** — Variable aggression (depends on 3-TF)
10. **M48/M49/M51** — Counter-trend rules (depends on 3-TF)

### Phase 4: Structural Trend
11. **M45** — Zone-violation trend
12. **M46ext** — Close-beyond-distal for structural trend

### Phase 5: Confluence Enhancers
13. **M43** — EMA20 trending-only filter (existing code needs: check `detect_trend()`, skip when SIDEWAYS)
14. **M44** — EMA20 multi-TF (depends on Phase 3)
15. **M40/M41** — MA crossover as +1 enhancer (wire existing `TrendFollowingAnalysis`)
16. **M59-M64** — Gap theory
17. **M70/M71** — RSI + divergence (existing UI checkbox, needs analysis logic)
18. **M67** — Bull/bear trap detection

### Phase 6: Risk & Trade Management
19. **M31** — Position sizing. **DONE for bought stock options (2026-12-31)**; shares still to do
20. **M32/M33** — R:R enforcement + stop discipline
21. **M72/M73** — Structural trailing stop
22. **M74** — Hit-to-hit stops

### Phase 7: Sector / Market Context
23. **M52-M54** — Index/sector/stock confluence (needs new data infrastructure)
24. **M55** — Sector +2 enhancer
25. **M56** — Investing vs trading mode

### Phase 8: Options
26. **Options module** — Awaiting spec documents

### Do Not Build
- **M57/M58** — Candlestick pattern detectors (excluded by directive; still stands)
- ~~**M69** — Conventional chart pattern detectors~~ — **directive REVERSED
  2026-08-06.** Shipped as the Chart Pattern Scanner, built as a separate
  pipeline so the zone engine is untouched. See below.

---

## Shipped Since the Last Doc Update (`1979dc3` → `57cdf35`)

| Commit | What |
|--------|------|
| `45ddedb` | Rebuild trading sessions the data sources drop. Yahoo omits whole sessions and Jugaad loses parallel chunks; `fill_missing_sessions` rebuilds them from the NSE bhavcopy. 70 of 208 F&O stocks were missing 31 July — all 70 repaired. |
| `eb954a9` | Merge the alerts page into one sortable, clickable feed. |
| `95797d6` | One row per stock on the Alerts page, plus a Refresh button. |
| `fa7dcd7` | Persist alerts as they are sent, and stop the monitor stacking copies. History was flushed only at end of cycle (APLAPOLLO sent 07:23:20, written 07:29:35); cron restarted the never-exiting script daily, so instances accumulated — now guarded by an flock. |
| `8bb7cee` | Numbered pagination bar (`page_slice` / `pagination_bar`) and a red Alerts badge. Streamlit silently drops markdown colour directives in button labels, so the badge is CSS `::after`. |
| `50ad77b` | Fix the Reports universe falling back to 50 stocks — two faults, session-state memoisation and widget-state loss on rerun. See Gotcha 29. |
| `3e1b161` | Rebuild the Settings page to the new design. Live status strip (disk footprint, provider, monitor), Telegram setup, data management. Adds `alerts/monitor_control.py` and `utils/system_info.py`; unbuilt controls render disabled rather than hidden. 22 tests. |
| `bdda60c` | Sort the alert feed by time, not by origin. See Gotcha 31. 14 tests. |
| `eb93a7d` | Refine sidebar watchlist controls. |
| `7185ecb` | Run the Reports refresh at page level, not inside a button column. See Gotcha 30. |
| `c37385b`, `6f76404` | Chart Pattern Scanner — see below. |
| `57cdf35` | Improve stock detail chart styling. |

---

## Shipped Since (`cdb9eda` → `542e658`, 2026-08-07..11)

| Commit | What |
|--------|------|
| `61c2db3` | Polish the analysis results table. |
| `ea6bc97` | Configurable scan progress styles — five (capsule / donut / speedometer / pulse / ribbon), selectable in Settings, persisted as `scan_progress_style`. |
| `736fca8` | **Market heatmap dashboard** — `data/market_heatmap.py` (20 index/sector groups, batched Yahoo quotes, unweighted-basket fallback), `ui/pages/market_heatmap.py` (group grid → per-group stock tiles, `st.cache_data` quotes with scan overlays applied outside the cache), heatmap widget on the Market Overview. 6 tests. |
| `1eaf15c` | **Preserve scans across heatmap navigation.** Heatmap tiles are real URL navigations that can start a fresh Streamlit session, so: preferences are now RESTORED at launch (11 session keys — reverses the old "recorded, not restored" design; Gotcha 14 rewritten), a single-row `latest_analysis_snapshot` table restores the last scan, and the heatmap query-param handler uses an idempotency tuple. 5 tests. |
| `542e658` | Reports timing filters (same-day not "still due"; upcoming/recent windows) and chart navigation. 3 tests. |

Full heatmap spec: *Market Heatmap* in `requirements.md`.

---

## Chart Pattern Scanner (DONE — `c37385b`, `6f76404`, 2026-08-06)

M69, previously Do Not Build. Reversed and built as an independent pipeline:
`analysis/pattern_models.py`, `analysis/pattern_scanner.py`, seven modules
under `analysis/pattern_detectors/`, four pages under `ui/pages/pattern_*.py`,
and a `pattern_scans` table for cross-tab deep links.

Five families — Triangles, VCP / Tight Base, Range Breakouts, Flag / Pennant,
Double Top / Bottom. Zone output is consumed only as `zone_context`; nothing
here can write to a `Zone` or to `odd_score`.

**Verified behaviour** (measured, not assumed): on synthetic negatives the
triangle detector flags a clean uptrend 0 times, a flat channel 0 times, and
5.0% of 200 random walks — a fair rate for a shape that does occur in noise.
The gating (contraction >= 0.18, sequence score >= 0.62, apex window) is
doing real work.

### Fixed during review

- **Long-only risk/reward** — `_risk_reward` computed `stop = max(price -
  lower, 0.01)` regardless of direction, so a downside break clamped the stop
  to 0.01 and reported R:R of 6926.25 on live DLF. Now branches on direction;
  the same case reads 1.44.
- **Forming candle** — the detectors now drop the still-open bar
  (`_drop_incomplete_latest_bar` in `triangles.py`, `df.iloc[:-1]` in `vcp.py`
  and `range_breakouts.py`), matching `demand_supply.py` (Gotcha 1). Without
  it "Breakout Confirmed" appeared intraday and reverted by the close, and
  disagreed with `zone_context`, which comes from a pipeline that does drop it.

### Open (PENDING)

| # | Item | Detail |
|---|------|--------|
| 1 | **Test coverage** | 9 tests, all happy-path detection. Missing: negative cases (verified good by hand, pinned by nothing), boundary values on every threshold that decides output (`0.18` contraction, `0.62` sequence, `0.35` flat, `55.0` confidence floor, apex window), `_risk_reward` — which would have caught the bug above — plus `_passes_scan_settings` / `apply_result_filters` and the `save_pattern_scan` → `get_pattern_scan` round-trip. |
| 2 | Detection runs twice per symbol | `pattern_scanner.py` calls `_detect_family` with `zone_result=None` purely as a gate, then again for real. The gate is sound (it avoids paying for `DemandSupplyAnalysis` when there is no pattern) but the second full detection is waste — detect once, enrich after. Costs ~7ms per symbol, so this is a clarity problem, not a speed one. |
| 3 | Dead branches in `_breakout_bias` | The final three branches all return `"Neutral Until Break"`, so both `zone_context` checks do nothing. |
| 4 | Unused imports | The `pattern_types` block in `pattern_scanner.py` (12 names) and `bias_pill` in `pattern_detail.py`. |
| 5 | Layering | `storage/database.py` imports `analysis.pattern_models`. No cycle today — `analysis` imports nothing from `storage` — but it puts domain deserialization in the bottom layer, where every other table speaks plain dicts. |
| 6 | `_LOOKBACK` is a bar count | 120 bars is ~6 months daily but ~5 sessions on 15m, so the pattern window silently shrinks in wall-clock time as the timeframe gets finer. Probably too short to mean much intraday. |

---

## Known Issues (found in the 2026-08-12 codebase audit; fixed rows are marked)

Confirmed against the code. Ordered by likely impact.

| # | Issue | Detail |
|---|-------|--------|
| 1 | **FIXED (2026-12-31, feature/simplify-app) — Swapped export arguments on the results page** | Both names now go by keyword through `analysis_results._export_results`, and export file names are made path-safe (`export._file_part`). With the Demand/Supply strategy the swapped name carried a "/" into the file name, so the export pointed at a folder that did not exist. Original finding: `ui/pages/analysis_results.py:186-190` passes `(results, ctx["analysis_type"], ctx["wl_name"])` but the signatures are `_do_export_excel/_do_export_pdf(results, wl_name, analysis_type)` — every export from the results page writes the strategy name into the watchlist field and vice versa (and into the filename). The dead `_render_filter_sort_bar` path passes them correctly, so this regressed in the page split (`96d5c36`). |
| 2 | **"All Chart Patterns" empties the pattern results table** | `ui/pages/pattern_results.py:219` offers `["All Families", *PATTERN_FAMILIES]`, and `PATTERN_FAMILIES[0]` is `"All Chart Patterns"`. Only the `"All Families"` literal bypasses filtering; selecting `"All Chart Patterns"` compares every match's family against that string and returns zero rows. Two "all" entries, one of which silently filters out everything. `"All Families"` is also a bare literal not declared in `pattern_types.py` — exactly the drift CLAUDE.md's single-source rule warns about. |
| 3 | **FIXED (2026-12-31, feature/simplify-app) — NSE holiday table stopped at 2025** | 2026 (20 dates) and 2027 (19 dates) were fetched from NSE's own `/api/holiday-master?type=trading` (CM segment; `year=2027` for the second list) through the app's session and added to `_NSE_HOLIDAYS` — this is what sent eight stale alerts on 2026-12-25 (Christmas). `has_holidays_for_year()` was added, and the monitor logs one warning at start when the current year has no holidays listed, so the table cannot go stale silently again. |
| 4 | **FIXED (2026-12-31, feature/simplify-app) — `alert_monitor._run_cycle` double-wrote the config** | The end-of-cycle `save_alert_config(config)` (which wrote back the stale snapshot loaded at cycle start, undoing any settings change the app saved mid-cycle) was removed — every sent alert is already persisted through `_flush_history`'s re-read-and-merge, so the save added nothing and could only destroy. The monitor persists only what it owns (alert history, scan guards, gap registry), always by merge. |
| 5 | **Zone-proximity math implemented twice** | `alerts/zone_alert_checker.check_zone_alerts` and `alert_monitor._run_cycle` contain independent copies of the same distance/filter logic; a fix to one silently diverges from the other. The monitor could build its results dict and call the checker. |
| 6 | **`jugaad-data` missing from `requirements.txt`** | Installed in the venv (0.33.1) but not listed, so a fresh `pip install -r requirements.txt` produces a broken Jugaad source. |
| 7 | **FIXED (2026-12-31, feature/simplify-app) — NSE index refresh served stale data** | The stale-data half is fixed: `refresh_all_watchlists()` now clears `load_predefined_watchlists`'s `lru_cache` after a changing write, rewrites the file atomically and only when a list changed, pulls the F&O list from NSE's official `/api/underlying-information` (OI-spurts demoted to fallback), guards against implausibly small responses, and resolves the NSE host from the homepage redirect (`.com` → `.in`). The repo-dirtying half is by design (the JSON is git-tracked) and stays. |
| 8 | **Stale comment contradicts Gotcha 7** | `analysis/demand_supply.py:203-205` still describes `filter_zones` output as "overlaps merged" — merging is deliberately never invoked (dropped M65). A reader following the comment would conclude the merge is live. |
| 9 | **Settings "Last Used Selections" label is stale** | Preferences have been restored at launch since `1eaf15c`; the label (and the block's framing) still describes the old recorded-only behaviour. |
| 10 | **`alerts_on` has no sidebar UI** | `ui/components/alerts_toggle.py` lost its caller; the flag is still read by `run_scan` and persisted by the Run button, but nothing in the sidebar renders a toggle to change it. |
| 11 | **Pattern results export built eagerly** | `pattern_results._render_export_bar` builds both the Excel and the PDF bytes on every rerun (`st.download_button(data=...)` is eager), whether or not anyone exports. |
| 12 | **jugaad `NSELive` broken by NSE's `.com` → `.in` move (found 2026-12-31; RESOLVED 2026-12-31, feature/simplify-app)** | NSE's homepage now 301s `www.nseindia.com` → `www.nseindia.in`, and jugaad-data's `NSELive` hardcodes a `Host: www.nseindia.com` header that requests keeps even after following the redirect — every `NSELive` API call got a non-JSON edge page. All three parts are now off NSELive. **Fixed — dashboard index tiles:** `market_indices.fetch_nse_index_quotes` reads `/api/allIndices` through the app's own host-resolving session (`data.nse_indices.create_nse_session`, 8s single-attempt budget). **Fixed — Options Trade Lab live chain:** `data/nse_options.py` fetches `/api/option-chain-contract-info` + per-expiry `/api/option-chain-v3` through the same session (payload shape verified unchanged after the host move); contract kept — 20s worker budget, per-expiry merge, never raises. **Retired — per-equity quotes (heatmap mover revalidation and the Jugaad source's `fetch_quote`): none found; getSymbolData not ruled out (as of 2026-12-31).** Checked on `www.nseindia.in`: `/api/quote-equity` edge-blocked (403), `/api/equity-stockIndices` removed (404 for every index), `/api/chart-databyindex` returns an empty payload. On the NextApi `GetQuoteApi`, the equity-sounding function names tried returned "Invalid function", except `getSymbolData`, which failed differently (404, "Unexpected end of JSON input") and may only need more parameters; it was not pursued, and nsepython's source was not read. The heatmap repair therefore goes straight to Yahoo's fast quote (the dead NSE round trip and its circuit breaker removed) and `sources/jugaad.py::fetch_quote` fails fast with a clear log instead of paying a doomed session warm-up. jugaad's historical `stock_df` and the NSE bhavcopy are unaffected and still work (verified 2026-12-31). If a working per-equity quote endpoint turns up (try `getSymbolData` first), reinstate NSE-first repair behind the same session. |
| 13 | **FIXED (2026-12-31, feature/simplify-app) — alert monitor missed most trading days** | Alerts went out on only ~15 of ~80 trading days since September: the cron entry ran once at 03:45 on weekdays, so any day WSL was not up at that minute had no monitor at all. The cron line now runs every 5 minutes on weekdays (`*/5 * * * 1-5`, same command — user-managed) relying on the single-instance flock; the monitor exits silently when the lock is held and `_log` flushes every line. Supporting fixes: `save_alert_config` writes atomically (tmp + replace) and a failed `load_alert_config` read retries briefly then returns in-memory defaults WITHOUT rewriting the file (the old reset-to-defaults path disabled alerts and erased the bot token); `start_monitor` appends the app-started monitor's output to `logs/alert_monitor.log` (the cron file) instead of DEVNULL; holiday staleness warning per issue #3. |
| 14 | **DONE (2026-12-31, feature/simplify-app) — alert history clean-up** | `alert_history` had grown to 1,537 entries (1,488 zone alert records back to July). Added `prune_zone_alert_history` (pure) + `clear_old_zone_alerts` in `config/alert_settings.py`: they positively recognise zone alert records (`SYMBOL_PROXIMAL_DATE` / `SYMBOL_PROXIMAL` with a float proximal segment; gap prefixes excluded as well) and never touch gap state or unknown keys; the dated key's embedded date is the same local-date basis the cooldown key uses, so today's cooldown memory always survives. Persistence decides doomed keys from one read, then re-reads and deletes by key, so a concurrent writer's additions are never lost; nothing to remove means no rewrite. Surfaced as the Alerts page "Clear past alerts" button (confirm step; deletes before-today records permanently; feed reflects the result in the same run — no `st.rerun()`, per Gotchas 29/30) and as an automatic monitor tidy-up (`ZONE_ALERT_RETENTION_DAYS = 10`, at start + once per day, one log line when anything was removed). Caveat, by design: with cooldown "once per zone" (undated keys, aged by their stored timestamp) deleting an old record lets that zone alert again — the confirm text says so when that cooldown is active. |

### Dead code inventory (confirmed no importers/callers)

- `alerts/inapp.py` — every function wraps a `storage.database` function the UI calls directly.
- `ui/components/alerts_toggle.py:render_alerts_toggle` — see issue 10.
- `ui/pages/dashboard.py:_render_filter_sort_bar` / `_render_results_grid` and `ui/components/stock_card.py:render_stock_card` — the pre-split results grid (kept pending review, see *Dead Code — Awaiting Review* below).
- `ui/components/panels.py:pending_panel` — defined, documented, never called.
- ~~`ui/pages/placeholders.py:render_reports_page`~~ — REMOVED 2026-12-31. The file held only this shadowed function and the Trade Journal placeholder; it was deleted when the journal page was built.
- `analysis/long_term.py`, `analysis/intraday.py` — legacy single-axis modules with no importers; `analysis/short_term.py` is still imported for `_compute_rsi` (chart RSI subplot) only.

---

## Research Engine V1 (BUILT — on feature/research-engine, pending merge to develop/main)

The two-layer F&O research study (816,937 simulated trades; see
`research_engine/output/FnO_Pattern_Research_Report.docx` and
`Overall_Strategy_Engine_Report.docx`) shipped as a separate subsystem:

- `research_engine/harness/` — the reproducible backtest (CLI-run, survivorship
  patch quarantined behind `enable_backtest_mode()`).
- `research_engine/store.py` + `importer.py` — separate DB at
  `~/.market-lens/research_engine.db`; Run 1 = "2026-08 in-sample year".
- `ui/pages/research_page.py` — "Market Lens Research Engine": Findings,
  Trade Candidates (historical, with outcomes), Run Research (V2 placeholder),
  Engine Config (read-only), Validation History (+ Re-import).
- Sidebar "Research ↗" opens `?research=1` in a new tab (separate session).
- 15 tests incl. the isolation guard (page import must not patch `score_zone`).

### Research Engine — Out-of-sample validation (DONE, Run 2)

Run 1's parameters were applied FROZEN (no re-fitting) to the prior year
(2024-08-11..2025-08-10, daily+weekly, 63,420 trades; intraday history that
old is unavailable). `research_engine/harness/oos_validate.py`; imported as
Run 2 "2024-25 out-of-sample (daily+weekly, frozen params)".

**The engine survives at roughly half strength** — TAKE +0.045R (n=4,928,
PF 1.07) vs NO TRADE −0.056R; AVOID was the worst bucket (−0.187R). Decision
ordering held. Expect this in-sample→OOS decay pattern in every future run.

Twice-validated (build with confidence): Gap-Up Continuation daily
(+0.41 → +0.34R), Fresh Zone Touch daily (+0.09 → +0.10R) and weekly
(+0.07 → +0.09R), MACD bull cross weekly (+0.28 → +0.31R, n=99), the
zone-location gate itself, and trap T4 breakout-without-volume (+2.9 →
+2.3pp stop uplift — the only trap that replicated on stops).

Exposed as in-sample flukes (do NOT build): weekly hammer (−0.23R OOS) and
morning star (−0.26R) — the old R4 recommendation is cut back to its
MACD-cross part only; RSI/stochastic divergence daily (−0.19/−0.20R); MACD
cross daily (−0.13R); weekly demand bounce (−0.11R). Traps T13/T9 faded to
~zero stop-uplift OOS (keep as informational flags, not hard gates); T10
stale zones was strong OOS (+5.6pp) after being negligible in-sample —
regime-sensitive, but consistent with the app already excluding 2+-tested
zones.

### Research experiments log (research-only; no product changes)

**Gap definition A/B — prior HIGH vs prior CLOSE (2026-08-24, DECIDED: keep
production rule unchanged).** `harness/run_gap_ab.sh` + `gap_ab_analysis.py`,
both test years, daily+weekly; results in `output/gap_definition_ab.csv`.
Close-based gaps are a SUPERSET of the production rule, so the question is the
marginal cohort (clears the prior close but not the prior high — "partial
gaps"). Findings (daily): the marginal cohort is genuinely profitable in both
years (+0.14R / +0.16R, PF ~1.3, ~700 trades/yr) but roughly HALF the
production rule's edge (+0.41R / +0.34R, PF 1.9–2.3) with nearly double the
stop-loss rate (~48% vs ~25–34%). Weekly: unusable under either definition.
Decision: production stays high-based; the partial-gap cohort has passed the
two-year bar and could later ship as a clearly-labelled weaker second tier if
breadth is ever wanted. The `gap_up_close_go` setup stays in the harness as a
research-only setup and gets re-validated for free in future runs.

**Gap-day base rates (2026-08-24, myth check).** Across both years, the
gap-up candle itself is a coin flip: full gaps closed green 49.0% of the time
(baseline any-day: 46.1%), mean open→close −0.03%, and 34% faded >1% from the
open. The scanner's edge never lived on the gap day — the close-holds filter
splits the coin flip after the fact and the +0.34R plays out over the
following sessions. Supporting the full-gap definition: only 20% of full gaps
filled back to the prior close intraday vs 46% of partial gaps.

**Possible future experiment:** a 1.3% threshold ROBUSTNESS sweep (0.8%–3%).
The number was inherited from GTF M5 a priori, never optimized — which is why
the OOS validation is clean. The sweep's goal would be confirming the edge
sits on a plateau, NOT picking a new "best" value (that would be curve-fitting).

### Options Trade Lab V1 (BUILT — `9a51b1e`, 2026-08-27)

Research Engine sub-page (`active_page="options_trade_lab"`, entry button on
the Research page, `?options_trade_lab=1` deep link) that researches ONE
bought CE/PE idea in two layers: stock setup (point-in-time, frame cut at the
research/buy date — no lookahead, test-pinned) and option suitability. Built
to the externally-reviewed design: Premium Burden rating (never
cheap/expensive — no IV history exists), observed-flags-only sideways/trap
scores with a data-coverage meter (missing data reduces coverage, never adds
risk), market/sector shown as unscored context (per the OOS finding),
three-badge expiry model (Confirmed by NSE / Unverified suggestion / Manual —
accepting a suggestion is MANUAL confirmation; analysis refuses to run on an
unconfirmed suggestion), lots × lot size × total-quantity arithmetic (lot
size user-entered), live NSE option chain via `data/nse_options.py` behind an
explicit fetch (20s timeout; per-strike IV of 0 treated as missing; schema
verified against the live endpoint; NSE's v3 endpoint serves one expiry per
request so the wrapper fetches each listed expiry and merges — without that,
far-month contracts silently fell back to proxy metrics), intrinsic/time-value
decomposition
(exact only with user-supplied spot timestamps, else daily-close proxy, else
descriptive; theta and IV never separated), post-trade learning notes, saves
to `trade_lab_analyses` in the research DB. Pure logic in
`research_engine/trade_lab.py`; 21 tests incl. the CDSL-shaped fixture, the
containing-zone anchor rule, the no-lookahead pin and the per-expiry
chain-merge behaviour.

V1.1 candidates: importer materializes per-symbol zone-resolution stats
(currently "not in store" in the coverage meter), multi-strike comparison,
saved-analyses browser, Word/PDF export.

### Research Engine V2 (PENDING)

| # | Item | Detail |
|---|------|--------|
| 1 | Detached background runner | flock-guarded process + `monitor_control`-style probe + progress file; wire the Run Research tab. |
| 2 | Production graduation (twice-validated list only) | **Gap-Up Continuation daily scanner: BUILT** — Signals page (`ui/pages/gap_signals.py`), single-source detector + lifecycle tracker (`analysis/gap_signals.py:track_signal`, simulator-parity tested) now imported by the harness, `gap_scans` cache table, chart overlay via `?sig=gapup`, Evidence rank (sorting aid; T9/T13 informational only), confirmed-EOD signals from the last 60 sessions grouped into Active / Target hit / Stop loss hit / Time-stopped tabs with counts. **Telegram alerts BUILT (V1.1, `alerts/gap_alerts.py` + monitor hooks):** confirmed-signal alerts after the close (16:00 IST, session-keyed so downtime is caught up for ≤2 sessions with LATE labelling and live status), intraday stop-loss/2R-target touch alerts (5-min polling over the `gap_registry`, provisional + deduped), authoritative EOD resolutions incl. time-stops, three-source bar acquisition (Yahoo daily → intraday synthesis → NSE bhavcopy), per-send history flush, `conditions.gap_alerts` toggle. Still pending: SMA50 gate on fresh zone touches; weekly MACD-cross scan; T4 volume gate + chips in the Pattern Scanner; RR-to-opposing column. |
| 3 | Live candidate generation | Apply the gate stack to a fresh scan (frozen, twice-validated parameters). |
| 4 | Rolling re-validation | Re-run OOS quarterly as new data accrues; watch Run-over-run drift in Validation History. |
| 5 | Real institutional data | NSE delivery %, F&O OI build-up, FII/DII before the Institutional Support Score gets any veto power (OBV/AD tested harmful; VWAP alignment +0.099R was the one good proxy). |

---

## Trade Plan on Every Zone (DONE — 2026-12-31, #13 M1 + #14 M7)

`analysis/trade_plan.py` turns a Demand/Supply result into entry, stop loss,
Target 1 (1:2), Target 2 (1:3) and the room to the opposing zone. Pure, tested
(`tests/test_trade_plan.py`), and read by every surface: the chart lines (with a
toggle), the Trade Plan panel, the scan table, the Excel and PDF exports and the
Telegram zone alert. The zone engine is unchanged. The analysis result gained
one key, `atr14`.

Known differences, all by design:

- **Scan and chart can disagree at the same candle size.** The scan loads 1y of
  daily bars and the chart 5y, so the chart can see older zones. Measured on 50
  large-cap stocks: 40 identical, 7 differed only in room, and 3 had a plan on
  the chart but none in the scan. The plan states its history for this reason.
- **One zone per row (follow-up, 2026-12-31).** The first version showed the
  highest-scoring zone in the Zone / ODD / Action columns beside a plan for the
  nearest tradeable zone: in a 224-stock F&O scan 88 of 181 plans were for a
  different zone, 29 of them on the opposite side. Now `trade_plan.setup_row`
  picks the zone for every surface: the plan's zone when there is a plan, the
  highest score only when there is none. It feeds the scan table (columns,
  sort, Status / Strength filters, summary cards), the sidebar screener's
  score / strength / proximity test, the Excel and PDF exports, and the chart
  page's header badge and Setup rail.
- **Tidy-up (2026-12-31): the dashboard and heatmap follow too.** Best Long /
  Best Short, Top Opportunities, scan breadth, the selected-stock card and the
  heatmap tile label (one shared `market_heatmap.setup_label`) now read
  `setup_row`. Best Long lists only BUY stocks and Best Short only SELL; Top
  Opportunities lists BUY and SELL first, then WAIT, each by ODD score, and
  shows the real Action. Breadth "Tradeable" is the count of BUY and SELL
  stocks. `has_setup` and `setup_count` are unchanged.
- **Still separate, by decision:** `_zone_state_counts` (near demand / near
  supply / waiting: zones near price, a different question), the engine's own
  `status` / `strength` / `summary` text (nearest zone by midpoint), and the
  Zone Confirmation screener mode, which keeps its own zone list.
- **"Clear" was an overstatement.** The plan only sees displayed zones (score 5
  or more, tested at most once), so a plan with nothing ahead now reads "No
  strong zone ahead" (panel, Telegram, exports) or "None strong" (table and
  export cells), with a note that weaker or repeatedly tested zones are not
  counted. Wording only.
- **PDF export text.** The rupee sign printed as a black box (Helvetica has no
  such glyph; reportlab fell back to a symbol font) and "M&M" / "F&O" printed
  as "M&M;" / "F&O;" (unescaped Paragraph markup). The PDF now writes "Rs."
  and escapes every outside string. Excel and the screen keep the rupee sign.
  The summary table is 431.6pt of 439.27pt at worst case, pinned by a test.
- **An alert can say "No trade plan".** Alerts fire for the nearest zone on
  either side, including zones against the trend.

## Options Position Size (DONE — 2026-12-31, #32 M31, bought stock options only)

How many lots of ONE bought call or put fit inside the user's own loss limit.

- **Settings.** Settings > Position Sizing: "Trading money" (no default, empty
  means not set) and "Risk per trade (%)" (default 2, allowed 0.25 to 10),
  with the rupee limit shown. Saved in the preferences file and nowhere else:
  never logged, exported or put in a Telegram message (tested).
- **Rule** (`analysis/position_size.py`, pure). Limit = money x risk %. Cost
  per lot = premium x lot size. Lots = floor(limit / cost per lot). The whole
  premium counts as the loss. Zero lots is an answer ("0 lots: too big for
  your limit"). A missing input is "no size" with the reason, never an
  estimate.
- **Premium.** The ask when there is one, otherwise the last traded price,
  labelled as that.
- **Lot size** (`data/nse_lot_sizes.py`). NSE's market-lots file,
  `nsearchives.<host>/content/fo/fo_mktlots.csv`, through the app's own
  session; one column per expiry month. Verified 2026-12-31 against the F&O
  bhavcopy's per-contract lot size: December INFY 400, VEDL 1150; January
  INFY 500, VEDL 1975; RELIANCE 500 and M&M 200 in both. NSE replaced the
  file on the night of the December expiry. Cached on disk for one day.
- **Estimated loss at the stop loss.** Black-Scholes at the plan's entry and
  at its stop loss, the strike's own IV unchanged, today's days to expiry,
  interest rate 6.5% and no dividend (named constants). Information only.
- **Estimated result at Target 1** (added 2026-12-31). A cheap, far strike
  can fit the loss limit and still lose money when the stock reaches the
  target, because time value drains on the way. Same Black-Scholes function,
  IV and constants. Baseline = the option's estimated value with the stock at
  the plan's entry and today's days to expiry (NOT today's premium). Result =
  value with the stock at Target 1 minus the baseline, for the target reached
  the same day, after 10 days and after 20 days; a case on or after expiry
  day is skipped. Shown per lot, losses in the warning colour, with the
  break-even at expiry.
- **Break-even from the entry, not today's premium** (corrected 2026-12-31).
  The break-even first used today's ask, but the plan buys when the stock
  reaches the entry, when the premium is different, so the warning showed on
  nearly every contract. It is now the strike plus (call) or minus (put) the
  option's estimated value at the entry, the same baseline as the Target 1
  cases, labelled "Break-even at expiry (bought at the entry)". With no
  implied volatility it falls back to today's premium and the row says so.
  Seen on M&M, 25 Jan 2027 expiry, Target 1 3,542.95: the 3,450 call
  3,450 + 63.99 = 3,513.99, inside Target 1, no warning; the 3,600 call
  3,600 + 23.18 = 3,623.18, beyond it, warning.
  The page warns "This option could lose money even if the stock reaches
  Target 1." when any shown case is a loss or the break-even lies past
  Target 1. Information only: the number of lots never changes.
- **Where.** Chart page, Trade Plan tab, under the plan, behind a "Load
  options" button (nothing is fetched on page load). Demand plan = call,
  supply plan = put. Default strike nearest the stock price; default expiry
  the nearest at least 10 days away. The quick panel's "Position Size" row
  shows the lots once calculated.
- **Seen on 2026-12-31 with test money of 5,00,000 at 2%:** the at-the-money
  January option cost more than the 10,000 limit for both stocks tried (M&M
  19,150 a lot, UPL 17,818), so the default contract sized to 0 lots and one
  lot fitted only further out of the money.
- **Dashboard ranking, same change.** Best Long, Best Short and Top
  Opportunities tied at ODD 7.0 for dozens of stocks and listed them
  alphabetically. After Action and ODD they now sort by Target 1 not blocked,
  then distance from price to entry as a percentage (0 once reached), then
  symbol. Top Opportunities' empty "Entry Zone" and "R:R" columns became
  "Entry" and "RR (Min)", filled from the plan.
- **Not built:** sizing for shares, selling options, multi-leg positions,
  choosing the best strike, order placement, index options.

## Pagination Bar Kept Losing the Page Size (FIXED — 2026-12-31)

Found while paging the 224-row F&O scan: choosing "Rows per page: 100" and
then pressing a page arrow showed rows 21-40 at the default size of 20, with
the page list in a half-state. The page buttons in `panels.pagination_bar`
called `st.rerun()` before the rows-per-page selector was drawn, and Streamlit
discards the state of a widget a run does not draw (Gotcha 29). The size was
lost the same way on leaving the page and coming back.

Fix, in `ui/components/panels.py` only, for all three callers (Analysis
Results, Pattern Results, Reports): the buttons and the selector act through
callbacks, nothing calls `st.rerun()`, and the size lives in a plain session
key (`{key}_size`) that the selector only reports into. `tests/test_pagination.py`
drives the real bar through Streamlit's test runner; four of its tests fail on
the old code.

## Options pending tasks

| # | Item | Status |
|---|------|--------|
| 1 | Trade plan on every zone | **DONE** (2026-12-31), see above |
| 2 | Position sizing from a fixed rupee risk | **DONE for bought stock options** (2026-12-31), see "Options Position Size" below. Roadmap #32 M31. Sizing for shares is still pending |
| 3 | Trade journal | **DONE for bought stock options** (2026-12-31), see "Trade Journal Page" below |
| 4 | IV rank or percentile per stock | PENDING. No IV history is stored, so daily collection has to start first |
| 5 | Open-interest view: OI change, put-call ratio, highest-OI strikes | PENDING. The live chain fetch returns OI and volume per strike; nothing aggregates it or keeps the previous day |
| 6 | Expiry-week and F&O-ban warnings | **DONE** (2027-01-01), see "F&O Ban and Expiry-Week Warnings" below. Market-wide position limit percentages and "close to ban" lists are not built |
| 7 | Liquidity check on the chosen strike | PARTIAL. The Options Trade Lab flags a bid/ask spread above 10%; there is no OI or volume threshold and nothing outside the Lab |
| 8 | Scanner-to-option link suggesting strike and expiry | PENDING |
| 9 | Multi-timeframe confirmation | PENDING. Roadmap Phase 3 (#17 to #20) |

---

## Pending — Discussed, Not Started

### UI Redesign — Open Decisions (PENDING, 2026-08-03)

Awaiting a call from the user; nothing blocked on implementation.

| # | Item | Options |
|---|------|---------|
| 1 | **Sidebar dark navy rail** | Cards restyled as navy panels **(A, recommended)** vs flattened to labelled sections (B) |
| 2 | Sidebar popovers / dropdown lists | Light **(recommended)** vs dark. They render in a portal outside the sidebar, so "dark" also darkens the main-area Export popover and the results-page dropdowns — see Gotcha 21 |
| 3 | Run Analysis indigo `#5B5BD6` | Sidebar-only override **(recommended)** vs changing `primaryColor` app-wide, which recolours main-area primary buttons |
| 4 | Market status block | Mockup form (red CLOSED chip + NIFTY level and change) **(recommended)** vs today's amber card |
| 5 | **Overview tab on the stock detail page** | It duplicates the chart rail — Setup Summary and Quick Trade Plan render in both, and only Key Levels is unique. Drop it (move Key Levels into the rail), keep it as a chart-free small-screen view, or repurpose it |

### Dead Code — Awaiting Review (PENDING)

`_render_filter_sort_bar` and `_render_results_grid` in `ui/pages/dashboard.py`
are defined but unreachable. They lost their caller when the results grid moved
to `ui/pages/analysis_results.py` in `96d5c36`. Exports, filters and sorting
were rebuilt on the new page; the zone-proximity alert banner they also
contained was NOT, and is now the Alerts page (`0fb5106`). The orphaning also
strands `render_stock_card` in `ui/components/stock_card.py` (241 lines; only
`build_detail_url` from that module is still live).

Roughly 130 lines in `dashboard.py` plus the card component. Left in place at
the user's request pending review — the decision is whether anything in them
is still wanted before deletion. The full dead-code inventory is under *Known
Issues* above.

### Reports Page — Phase 2 (PENDING)

Phase 1 shipped the results monitor on live yfinance data. Deferred:

- **OI / Vol Spike column** — needs an F&O derivatives pipeline
  (`jugaad_data.derivatives_df` / `bhavcopy_fo_raw`) with its own history and
  cache. Column is present and blank.
- **BMO / AMO session column** — yfinance carries no reliable Indian
  pre/post-market marker. NSE publishes board-meeting intimations with the
  session, but only as unstructured announcements. Column is present and
  blank; do not guess it.
- **Result alert subscriptions** — "result today", "result tomorrow", "EPS
  surprise", "price reaction after result". Phase 1 shows the existing
  zone-alert count only.
- **Full F&O refresh does not switch the view.** The refresh button fills the
  cache for all 208 symbols but leaves the `Only F&O` toggle off, so the table
  still shows the smaller universe and the refresh appears to have done
  nothing. Should enable the toggle on completion — one line.
- **Sector coverage.** Sectors come from the seven shipped sector watchlists,
  which cover 129 of the 208 F&O stocks; the rest show `—` and do not
  contribute to the reaction heatmap. Either extend the lists or accept the
  gaps. `yfinance info["sector"]` is the alternative but costs a network call
  per symbol and uses US-style taxonomy.
- **EPS surprise outliers.** Loss-making comparison quarters produce values
  like `-143.5%` (observed on INDIGO), which trip the 5% High Impact
  threshold. Consider capping or special-casing.

### Trade Journal Page (DONE — 2026-12-31, bought stock options)

Options pending task 3. `feature/simplify-app`, not yet committed.

- **Code.** `analysis/trade_journal.py` (all the arithmetic, pure, no
  logging), table `journal_trades` and its functions in
  `storage/database.py`, `ui/components/journal_add.py` ("Add to journal" on
  the Trade Plan tab), `ui/pages/trade_journal.py` (the page).
  `ui/pages/placeholders.py` is deleted. Tests: `tests/test_trade_journal.py`.
- **Storage.** No foreign key to stocks or watchlists, so deleting a
  watchlist cannot delete a trade. `init_db` adds the table to an existing
  database and touches nothing else. No Settings clear button reaches it.
- **Adding a trade.** Prefilled from the plan and the size; the user types
  the price paid per share, the lots, the date, a Practice switch and a
  note. A cost over the limit is warned about, saved and marked. The plan's
  numbers are copied into the entry and never change afterwards. A double
  click saves once (form token, and a UNIQUE token in the table).
- **Page.** A real/practice switch (real by default; the two are never
  mixed), the summary of closed trades (number, win rate, average win,
  average loss, total; by exit reason, by buy or sell plan, by ODD score;
  "Too few trades to judge yet" under 20 closed), open trades with days to
  expiry and a caution within 7 days, close / edit / delete with a confirm
  step, add by hand, and a CSV download with a money-figures note. No live
  prices are fetched.
- **Arithmetic.** Profit or loss = price received x lot size x lots, minus
  price paid x lot size x lots, minus charges. Percentage = profit or loss /
  total paid.
- **Seen on 2026-12-31 on a temporary copy of the app data** (test money
  5,00,000 at 2%, limit 10,000; M&M 25 Jan 2027 3600 CE, 200 a lot):
  real trade, 1 lot at 42.50 = 8,500 paid; sold at 60.00 = 12,000; charges
  100; 12,000 - 8,500 - 100 = +3,400, +40.0%. Practice trade, 2 lots at
  43.05 = 17,220 paid (over the limit: warned, saved, marked); sold at
  30.00 = 12,000; 12,000 - 17,220 = -5,220, -30.3%. Real summary: 1 closed,
  100%, total +3,400. Practice summary: 1 closed, 0%, total -5,220.
- **Not built:** live profit on open trades, partial exits, selling options,
  multi-leg trades, share trades, broker import, order placement.

### F&O Ban and Expiry-Week Warnings (DONE — 2027-01-01)

Options pending task 6. `feature/simplify-app`, not yet committed.

- **NSE's file, checked before building** (app's own NSE session, archive
  host `nsearchives.nseindia.in`): `/content/fo/fo_secban.csv` and the dated
  `/archives/fo/sec_ban/fo_secban_DDMMYYYY.csv` both answer 200 `text/csv`.
  Line 1 is `Securities in Ban For Trade Date 04-JAN-2027:`, then `1,SAIL`.
  An empty list is `Securities in Ban For Trade Date 17-NOV-2026: NIL`. A
  dated file that does not exist answers 404 with an HTML page. NSE replaces
  the current file on the evening before the date it names: 17:39 to 23:50
  IST over 34 files (16 Nov 2026 to 4 Jan 2027). SAIL was the only stock in
  the ban for 1 Jan 2027 (dated file) and for 4 Jan 2027.
- **Code.** `data/nse_fno_ban.py` (reader, cache, the three answers),
  `analysis/expiry_week.py` (pure), `ban_tag` in `ui/components/panels.py`,
  and the surfaces: `ui/components/option_sizing.py`,
  `ui/pages/analysis_results.py`, `ui/pages/market_overview.py`,
  `alerts/telegram.py`, `alert_monitor.py`. `run_scan` in
  `ui/pages/dashboard.py` fetches the list. Tests: `tests/test_fno_ban.py`,
  and `tests/conftest.py` keeps all tests off NSE for it.
- **Rules.** In ban, not in ban, not checked. Only a valid list for today's
  session or, after the close, the next trading day counts; everything else
  is "not checked". No network on page load. Nothing stored in a scan.
- **Expiry.** Last Tuesday, or the previous trading day when that is a
  holiday: January 2027 gives Mon 25 Jan. The rule matched NSE's live chain
  for SAIL, M&M and RELIANCE on 2027-01-01 (25 Jan, 23 Feb, 30 Mar 2027).
  Expiry week is 7 calendar days or fewer.
- **Seen on 2027-01-01/02 on a temporary copy of the app data.** The saved
  scan opened with "F&O ban list not checked: it has not been loaded yet."
  and no tag. After running the F&O scan (224 stocks): "F&O ban list for 04
  Jan 2027: 1 stock listed here is in ban (SAIL)." and a BAN tag beside
  SAIL's SELL. SAIL's Trade Plan tab showed the red warning above the size,
  and after Load options the size was still there: 145 PE at 1.75 x 4,700 =
  8,225 a lot against a 10,000 limit, 1 lot.
- **Journal close form (same change set).** The form opened at price 0 and
  reason "Target 1", so a stray click saved a total loss marked as a target
  hit. Both now start empty and the close is refused until both are filled
  in; a typed 0 is still accepted; the form stays open after a refusal.
- **Not built:** market-wide position limit percentages, "close to ban"
  lists, blocking or hiding stocks, and ban or expiry columns in the exports.

### Alerts Never Persist for Index Watchlists (PENDING)

`check_and_trigger_alerts` only writes an alert when `stock.id` is set.
Predefined index watchlists build their stocks with `id=0`, so scanning
Nifty 50 produces zone-proximity matches on the Alerts page but writes no
history and sends no Telegram message. Pre-existing behaviour, made visible
by the Alerts page in `0fb5106`. Decide whether index scans should alert.

### Zone Confirmation Grading (PENDING)

The results table grades confirmation as Strong (confirmed-zone score >= 4.5)
or Moderate. That threshold is a placeholder chosen during implementation and
was never confirmed against the GTF methodology.

### Main-Area UI Pass (PENDING)

The sidebar was redesigned in `6eec011`; the main pages were deliberately
left alone and now look unstyled beside it.

- ~~**Dropdown borders**~~ — DONE, see *Select Control Borders* below.
- ~~**Page width cap**~~ — DONE in `96d5c36`; `stMainBlockContainer` is capped
  at 1600px.
- **Card treatment** for the Settings page sections, matching the sidebar.
- **`STRENGTH_BG` / `STRENGTH_COLORS`** in `analysis/base.py` are Bootstrap 4
  alert colours (`#d4edda`, `#fff3cd`, `#f8d7da`) and look dated against the
  current palette. They stay green/amber/red — they are semantic — but the
  shades want refreshing.

**Constraint:** the main canvas must stay white. `backgroundColor` in
`.streamlit/config.toml` is app-wide, so tinting it also tints the area the
Plotly charts render on, whose colours were chosen against white. Put cards
on a white canvas rather than tinting the canvas.

(By contrast, the unused `stock_df` import in `jugaad.connect` is
deliberate — an import probe paired with the `except ImportError` below it.
pyflakes flags it because pyflakes does not honour `# noqa`.)

---

## Completed Features (Non-GTF)

### Global Cues Pre-Open Card (DONE — `13bea23`, 2026-09-02)

Graduated from the global-markets influence study (`bead996`; full report
in `research_engine/output/global_influence/GLOBAL_INFLUENCE_REPORT.md`,
10 years, 45 series, no-lookahead calendar). The study's verdict frames
the card: global cues price the OPENING GAP (Asian same-morning opens
corr 0.45–0.58, US close ~0.53, US VIX −0.44; ES overnight drift adds
~0.40 beyond the US close) and stop predicting after 09:15 (all
open-to-close correlations within −0.10..+0.05). Refuted along the way:
rupee-weak→IT-next-day, Europe's open driving India's afternoon, and
previous-day Asia closes as signals.

The card (`data/global_cues.py` + dashboard panel) shows US overnight /
Asia opens / commodities-FX-rates chips, a gap-bias strip quoting the
matching rule's historical frequency and sample size, sector flags
(crude→OMC/paints/airlines, copper→metals, gold→gold names, Nasdaq→IT)
and risk banners (US VIX spike, DXY+yields combo) at validated
thresholds only, and the honesty caption verbatim. Preference-gated
(5th Dashboard Content toggle, default on); hidden card fetches nothing.

A second study committed alongside (`deda146`): the 9/21-EMA-cross /
EMA+pivot / EMA+pivot+VWAP daily logics — pivot variants refuted (select
slightly worse-than-average next days), 9/21 cross long a weak
non-graduating +1.7pp one-day effect (+0.05R, PF 1.08).

### Configurable Dashboard Panels + Option-Index Overview (DONE — `410d314`, 2026-08-28)

Settings gained a **Dashboard Content** panel with four persisted toggles
(`config/preferences.py` defaults): indices overview, scan overview,
selected-watchlist movers, and All NSE market movers. The expensive panel —
All NSE movers, which builds and quotes the full stock universe — defaults
OFF, and a disabled mover panel builds no quote universe at all
(test-pinned via `_dashboard_mover_universes`). Market Bias survives the
indices panel being hidden through a NIFTY-only fallback fetch.

The overview strip grew from two headline indices to the eight NSE/BSE
option-enabled underlyings (NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY,
NIFTY NEXT 50, NIFTY INDIA FPI 150, SENSEX, BANKEX), fetched concurrently:
Yahoo history supplies sparkline + 20 EMA where covered, a live NSE
all-indices quote overlays the headline level/change, and indices without
Yahoo history degrade to "NSE quote" with "20 EMA unavailable"
(`ema20=None`) rather than a fabricated trend. Live-verified: Yahoo's
`^NSMIDCP` is NIFTY NEXT 50 despite the mnemonic, camelCase `fast_info`
keys resolve, and all six configured NSE index names (including
NIFTY INDIA FPI 150) exist in the live feed. 8 new tests (571 total).

### Select Control Borders (DONE — `c4d3fa9`, then app-wide, 2026-08-02)

The border was never missing. Streamlit draws a 1px border on every select
control and colours it **white**, so against the white section cards, the
white main canvas and the cream popover surface it measured a contrast ratio
of 1.00–1.08 — invisible. Only the colour changes (`#C6C4BC`, and `#4A5361`
on hover/focus); the box, radius and metrics stay Streamlit's, so nothing
shifts by a pixel.

| Surface | Before | After |
|---------|--------|-------|
| Sidebar (Data Source, Watchlist) | 1.00 | 1.75 |
| Screener popover (Proximity, Min ODD Score) | 1.08 | 1.61 |
| Main area (filter bar, Watchlists page) | 1.00 | 1.75 |

The rule is **deliberately unscoped**. `c4d3fa9` scoped it to the sidebar and
reached neither the popover (portal, outside the sidebar element — Gotcha 21)
nor the main filter bar, leaving the same defect one click away in two
places.

Two selector traps recorded as Gotchas 20/21: this build renders
`react-aria-ComboBox` with **no BaseWeb elements at all**, so the previous
`[data-baseweb="select"]` rule matched nothing while looking correct; and
popover bodies render outside the sidebar. Verify UI selectors against the
running app — a wrong selector fails silently and looks exactly like a wrong
value.

### Discarded Quote Fetch Removed (DONE — 2026-08-02)

`yahoo_finance.fetch_quote` assigned `hist = ticker.history(...)` and never
read it; all eight returned fields come from `fast_info`. Deleted.

Re-measured cold, on two disjoint 8-symbol sets so neither path reuses the
other's cache: **209ms → 124ms per quote, 85ms saved, 4.2s across a 50-stock
scan.** The previously recorded "260ms → 42ms, ~11s per scan" was measured
warm and overstated the gain.

Output verified identical across 8 symbols and all 8 fields against a
byte-for-byte copy of the old implementation. `fast_info` reports live traded
values and is not dividend-adjusted, so the `auto_adjust=False`
unadjusted-price guarantee that `history()` needs does not apply to this path.

### Zone Confirmation Screener (DONE — `f8aae8a`, 2026-08-02)

Was "Trade Confirmation Filter (PENDING)". Full spec in
`requirements.md` → *Zone Confirmation Screener*. How the open questions were
resolved:

- **The score blocker** — resolved by the *contained* option: a separate
  `filter_confirmation_zones` over the same raw zones with its own 3.5 floor.
  `filter_zones`, `_MIN_DISPLAY_SCORE` and `odd_score` are untouched, so
  charts and alerts are unaffected. Confirmed by A/B: HEAD and the feature
  branch run against one cached set of OHLCV frames for 12 stocks produce
  byte-identical zones, scores, status, trend and summaries with the mode off.
- **The 5.0 arithmetic was worse than recorded.** The old note covered
  once-tested zones (2.5/3.5/4.5/5.5). Zones tested 2+ times have freshness
  0.0 and reach only 1.0–4.0, so the 5.0 cutoff excluded them *entirely* —
  not just the imperfect ones. 3.5 admits a once-tested zone that earned at
  least one of strength/time, and a repeatedly-tested zone only at 4.0, its
  own ladder's maximum.
- **Recency** — resolved with `_CONFIRMATION_MAX_BARS_SINCE_TEST = 10`.
  `_bars_since_last_confirmation` replays M3's cycle definition to date the
  last exit; deliberately kept in the confirmation path rather than added to
  `Zone`, so scoring is not disturbed.
- **Nearest-per-side cap of 1** added — the level price would meet next.

Measured on Nifty 50 / Swing Trading / Yahoo: **16 of 50 matched**.

Two traps worth remembering, both cost a debugging round:

1. **The scan and the chart use different windows.** The scan fetches the
   trading type's timeframe (1y for Swing), the detail chart the interval's
   (5y for Daily) — see Gotcha 11. A confirmed zone older than the scan
   window is invisible to the screener but drawn on the chart (RELIANCE:
   zone formed ~319 bars back, absent from a 246-bar scan). Not introduced
   here, but this feature makes it visible.
2. **The View link opens a new tab = a separate Streamlit session.** Until
   `cf` was added to the deep link, every chart opened from the dashboard
   rendered with the mode off and showed nothing (Gotcha 13).

### Telegram Alert System (DONE — `55922c9`..`75b2094`, 2026-07-22)
- Config UI on Settings page with bot token, recipients, conditions
- Telegram delivery module with HTML-formatted zone proximity messages
- In-app dashboard alert banner showing stocks near zones
- Background monitor script (`alert_monitor.py`) for market-hours scanning
- Three cooldown modes: once-per-zone-per-day, every-approach, once-per-zone-ever

---

## Implementation Notes

- **No Python code changes** were made during this cross-check. This plan is documentation only.
- **Stage separation must be preserved:** Stage 1 fields (especially `odd_score`) are never modified by Stage 2/3 enrichment.
- **Test-first approach:** Each new rule needs hand-crafted OHLC tests with inline arithmetic comments, covering both demand and supply sides, plus boundary values.
- **Dataclass immutability:** Use `dataclasses.replace()` for zone enrichment, not field mutation.
