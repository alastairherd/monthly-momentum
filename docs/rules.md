# Monthly Index Momentum Rules (Quality + 1-Year Smooth Momentum)

Complete reference for the current strategy rules, when to sell, superseded legacy rules, and live execution data.

## The Rules

1. **What you can buy:** Active shares in a major index on the day you buy.
   - **All World — UK-accessible (`MSCI ACWI` UK ISA exchanges):** Broadest practical pool for UK Stocks & Shares ISAs (`US`, `UK`, `Canada`, `Western Europe / Nordics`). Shares Trading 212 doesn't sell as real shares are left out: so far only Orion, which is a CFD there. Add others to `NOT_ON_TRADING_212` in [acwi.py](../src/monthly_momentum/acwi.py).
   - **US S&P 500:** Most thoroughly verified universe (tested over 60 years of Wharton CRSP + Compustat data back to 1966, including delistings).
   - **UK FTSE 100 / Full MSCI ACWI:** Also scored monthly using the same Quality + Momentum formula.
2. **When:** On the **first trading day of each month**, invest that month's deposit plus any takeover cash. In **January and July**, run the sell check first (rules 6 and 7) and add the money from sales and trims.
3. **How to score and rank (Entry):** Filter to active index members with at least 12 complete monthly return bars and valid annual accounts (`gross_margin` and `gp_to_assets`). Percentile-rank `[0–100]` every eligible stock across three metrics (using prices through the end of the previous month and the newest full-year accounts that ended at least 6 months earlier, the same delay as the backtest) and compute the weighted composite score:
   - **50% Smooth 1-Year Momentum (`12-1m / vol`):** Dividend-adjusted total return over the 11 months ending 1 month before the rebalance (skipping the most recent month to avoid short-term reversals), divided by the population standard deviation of the trailing 12 monthly returns (floored at `2.0%`).
   - **25% Gross Margin:** `gross_profit / total_revenue`, with gross profit before depreciation (Compustat's definition).
   - **25% Gross Profit to Assets (Novy-Marx profitability factor):** `gross_profit / total_assets`.
4. **What to buy:** Split the month's investable cash equally across the **top 3** (`Aggressive Top 1` and `Balanced Top 5` remain tracked alongside). Buy even if you already own a share, unless the purchase would take it above the 25% cap (from month 24); then buy the next-ranked name instead. If your broker does not offer a pick as a real share in your ISA (for example, only as a CFD), skip it and take the next-ranked name from the backup list in the [README](../README.md#this-months-picks).
5. **Never sell on a falling price alone:** There are no price stop-losses (`8%`, `10%`, or `50%`). Winners regularly endure steep interim declines before recovering.
6. **Sell check, in January and July only, before buying:**
   - Rank the universe on both:
     - **1-Year Quality + Smooth Momentum** (entry score above), and
     - **3-Year Quality + Smooth Momentum** (`36m total return / 36m monthly volatility` at 50% weight + `25%` Gross Margin + `25%` GP/Assets).
   - **Keep** any holding while **either** its 1-year **or** its 3-year Quality + Momentum rank stays inside the **top 20%** of eligible index stocks (e.g., Top 100 out of 500 in the S&P 500).
   - **Sell** the whole holding when it is outside the top 20% on **both** lists, or no longer in the index. The money joins that day's buys.
   - **Hold every new share for 6 months first**, counted in months from when you first bought it. One bought in January can be sold in July, and one bought in February not until the next January.
   - **Look at it by hand** when a holding is still in the index but has no score, because prices or accounts are missing. Keep it meanwhile.
   - Selling twice a year made the same on average as checking every month, and January and July were lucky months to pick; see [research.md](research.md#when-to-sell). The backtest behind the headline figures used the same two months, but kept a fixed top 100 and had no 6-month hold.
7. **25% Single-Stock Cap (from Year 2 onward):**
   - From month 24, also trim any holding worth more than **25%** of the portfolio, measured before that month's deposit, back down to 25%. The excess joins that day's buys.
   - This also happens in January and July only, but the 6-month hold doesn't protect a share from it.
8. **Takeovers & Setup:**
   - Cash from corporate takeovers goes into the next month's buys, whichever month that is.
   - Use a commission-free fractional-share broker inside a Stocks & Shares ISA (budgeting ~`0.15%` FX fee on non-UK shares and `0.50%` UK stamp duty on LSE shares).
   - Run this on a **minority slice** alongside a broad index tracker, and compare against the benchmark over 5+ years.

## Data You Need to Run It Live

This repository automates monthly collection and scoring on the 1st of each month:

- **Point-in-time constituent & price history:** Refreshed via `uv run monthly-momentum refresh --with-global`.
- **Annual accounts used for ranking:** Full-year figures from Yahoo Finance in [data/annual_accounts.csv](../data/annual_accounts.csv). Banks and insurers report no gross profit, so pre-tax profit before overheads and depreciation stands in for it.
- **Latest Yahoo Finance fundamentals (kept for research, not used for ranking):** Captured into [data/fundamentals_snapshots.csv](../data/fundamentals_snapshots.csv) (US S&P 500) and [data/global/fundamentals_snapshots.csv](../data/global/fundamentals_snapshots.csv) (ACWI + FTSE 100 / TSX 60 / STOXX 50) via `uv run monthly-momentum fundamentals --with-global`.
- **Deterministic offline scoring & buy plan:**
  - `uv run monthly-momentum report` regenerates `data/rankings/latest.csv`, `data/summary.json`, `data/global/summary.json`, [../README.md](../README.md), and [report.md](report.md).
  - `uv run monthly-momentum run --use-public --contribution 100 --pie my-pie.csv` prints what to sell and then what to buy, from the All World — UK-accessible list. It stops if the list isn't this month's, so `git pull` first.
    - `--pie` reads a Trading 212 pie export; repeat it for each pie. Without it, holdings come from `data/private/holdings.csv`.
    - Pie exports don't say when you bought, so the 6-month hold takes its dates from the live portfolio in [tracker.json](../data/live/tracker.json).
    - `--started 2026-11` (the month you first bought) lets the 25% cap begin after two years.
    - `--universe us`, `ftse100` or `world` plans from another list, and `--skip TICKER` passes over a share you can't buy.

## Superseded & Rejected After Testing

- **Legacy 3-Year Price-Only + 3-Month Filter (used through `2026-12`):** Ranking purely on 3-year total return with `3m >= 0%` had no profitability filter, entered mega-runs late, suffered deeper drawdowns (`-65%` to `-80%` on semi-annual portfolios), and delivered lower rolling win rates than Quality + 1-Year Smooth Momentum across the 60-year CRSP + Compustat study (`1966–2025`). The legacy price-only backtest tables remain in [report.md](report.md) because live Yahoo fundamentals snapshots began in `2026-12`.
- **3-Year Quality + Momentum as Entry Signal:** Even with quality weights, buying solely on 3-year return lagged 1-year entry (`12.6%–15.6%/yr` vs. `17.2%–18.2%/yr`) — 3-year strength works best as the **forgiving holding/retention filter**, not the buy trigger.
- **Debt in the score, faster accounts and a "still climbing" filter:** None beat the current rule. See [research.md](research.md#7-tests-of-the-current-rule-19662025-us).
- **Stop-losses (`8%`, `10%`, `50%`) and early hard exits (`<= 4 years`):** Sold temporary pullbacks in compounders and reduced long-run returns.
