# Public & Local Data Directory

## Public Committed Data (Tracked in Git)

All public market data, performance trajectories, charts, and mechanistic strategy outputs live directly in `data/` and `assets/`, and are refreshed automatically by the monthly GitHub Action (`.github/workflows/monthly-refresh.yml`) or manually via `uv run monthly-momentum refresh --with-global`:

- `data/constituents_history.csv` — Historical S&P 500 membership intervals (`fja05680/sp500` back to 1996 + live Wikipedia updates).
- `data/constituents.csv` — Current S&P 500 index constituents fetched from Wikipedia (`Symbol`, `Security`, `GICS Sector`, `GICS Sub-Industry`, `Date added`).
- `data/constituent_snapshots.csv` — Monthly point-in-time S&P 500 constituent roster snapshots accumulated across refreshes.
- `data/annual_accounts.csv` — Gross margin and gross profit / assets from each company's full-year accounts (US and global). The picks use the newest year that ended at least 6 months before the price month, as the backtest does.
- `data/fundamentals_snapshots.csv` — Not used for ranking. Monthly point-in-time US S&P 500 accounting fundamentals (margins, gross profitability, valuation, market cap) accumulated across refreshes.
- `data/monthly_prices.csv` — Completed monthly `close` and dividend/split-adjusted `adj_close` bars (20-year HF + Yahoo ratio-spliced series + `^SP500TR`).
- `data/rankings/latest.csv` & `data/rankings/history.csv` — Latest Top 10 and full US S&P 500 window history.
- `data/rankings/sell_check.csv` — Every S&P 500 member's 1-year and 3-year rank this month, with the top-20% cut-offs. The sell check reads this, because a holding can rank far below the Top 10.
- `data/model_holdings.csv` — Staged-exit tracking log for the US Top 3 model portfolio (matches `templates/holdings.example.csv`).
- `data/performance.csv` & `data/summary.json` — US S&P 500 variant equity & TWR NAV series (`assets/performance.png`, `assets/hero_vs_sp500.png`).
- `data/allocation_summary.json` — Monthly portfolio percentage weights and concentration metrics across US variants (`assets/allocation_sp500.png`).
- `data/funding_comparison.json` — Monthly DCA (`100/mo`) vs Day-1 lump-sum (`10,000`) & hybrid funding schedules across all four universes (`assets/funding_comparison_sp500.png`).
- `data/global/` — International & All-World datasets and reports:
  - `acwi_constituents.csv`, `acwi_snapshots.csv`, `acwi_monthly_prices.csv` — Official iShares MSCI ACWI (`ACWI`) holdings with UK retail Stocks & Shares ISA accessibility flags (`uk_accessible`, `uk_access_note`) and subunit-normalized Yahoo v8 monthly prices.
  - `fundamentals_snapshots.csv` — Monthly point-in-time global equity accounting fundamentals (ACWI, FTSE 100, S&P/TSX 60, EURO STOXX 50) accumulated across refreshes.
  - `constituents.csv`, `monthly_prices.csv` — Wikipedia `FTSE 100`, `S&P/TSX 60`, `EURO STOXX 50` constituents and monthly bars.
  - `fx_rates.csv` — Monthly `USD{CCY}=X` and USD cross FX pairs across all ACWI currencies.
  - `rankings/latest_acwi_all.csv`, `history_acwi_all.csv` — Unfiltered Full ACWI rankings with UK ISA accessibility columns.
  - `rankings/latest_acwi_uk_accessible.csv`, `history_acwi_uk_accessible.csv`, `model_holdings_acwi_uk_accessible.csv` — Filtered UK-ISA-accessible All-World winners and staged-exit log.
  - `rankings/sell_check_acwi_uk_accessible.csv`, `sell_check_acwi_all.csv`, `sell_check_ftse100.csv` — The same sell-check ranks for these lists. The live tracker uses the UK-accessible one.
  - `rankings/latest_ftse100.csv`, `history_ftse100.csv`, `model_holdings_ftse100.csv` — UK FTSE 100 picks and staged-exit log (`0.50%` UK stamp duty).
  - `performance_acwi.csv`, `performance_acwi_uk_accessible.csv`, `performance_ftse100.csv`, `summary.json`, `allocation_summary.json`, `funding_comparison.json` — Variant TWR, DCA, lump-sum funding schedules, and monthly portfolio allocation series powering `assets/performance_*.png` and `assets/allocation_*.png`.
- `data/research/quality_momentum_60y.csv` — Month-end value of `$100/mo` in the Quality + 1-Year Smooth Momentum Top 3, the old 3-year-return Top 3, and a top-500 US tracker, from the 60-year CRSP + Compustat study (`_60y` starts 1966, `_20y` starts 2006). 2026 rows use Yahoo Finance prices, and the last one is a part month valued on the date shown. `monthly-momentum study` rebuilds the rest from the raw files and compares them; those are licensed, so they are not in the repo. Powers `assets/new_rule_vs_market.png`.
- `data/research/rule_versions.csv` — Yearly return and worst fall of 504 reasonable versions of the rule, 1966–2025 and 2006–2025, written by `monthly-momentum study`. Shows how far the result depends on small choices. Nine extra rows never sell, to compare with.
- `data/research/strategy_holdings_20y.json` — Monthly value and profit share of the five most profitable stocks in each strategy (new rule, old rule, US tracker) from the same study, 2006 to 18 December 2026 (2026 from Yahoo Finance). Static. Powers `assets/strategy_holdings.png`.
- `data/live/` — The real forward-tracked portfolio, started 2026-11-25 (`monthly-momentum track`): `tracker.json` (inception and the ledger of monthly `$100` buys into the All World — UK-accessible Top 3, and of sales under the sell check and 25% cap), `daily_closes.csv` (dividend-adjusted daily closes in US dollars since inception for every holding plus the `ACWI` ETF), and `summary.json` (latest marks). Powers `assets/live_tracker.png`.

## Private / Personal Folders (Gitignored)

Personal ISA records and one-off broker/screener exports stay out of version control in gitignored paths:

- `data/private/` — Personal holdings logs, ISA transaction records, broker exports, and top-10 watchlists for staged exits (gitignored).
- `data/raw/` — Downloaded screener exports (e.g. Finviz or Market Chameleon CSVs) and raw ad-hoc market data dumps (gitignored).

Copy the header-only templates from [../templates/](../templates/) into `data/private/` or run `uv run monthly-momentum init` before recording personal portfolio data.
